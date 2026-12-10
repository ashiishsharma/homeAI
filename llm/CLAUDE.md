# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Ignore `.idea/` and its contents entirely.

## Two Machines

This checkout lives on a **macOS** workstation. The system it builds runs on a **separate Linux box**, `developer-HP-ZBook-15-G5`, under `~/Workspace/homeAI/llm` — the same monorepo layout as here, cloned from `github.com/ashiishsharma/homeAI`. The GPU, Ollama, and the tunnel all live there. Nothing you run locally exercises the GPU path.

macOS `python3` is 3.8, too old for this code. The local venv is built from `python3.11`; the containers run 3.11; the ZBook's system Python is 3.10.

## Commands

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # setup
.venv/bin/python -m pytest -q                                    # all tests
.venv/bin/python -m pytest tests/test_skill.py -q                # one file
.venv/bin/python -m pytest -q -k chunk                           # by name
.venv/bin/python -m ruff check --fix src tests                   # lint

docker compose up -d --build      # full stack (needs .env; see README)
docker compose logs -f worker     # where generation is observable
```

Tests are hermetic: `respx` fakes Ollama, `fakeredis` fakes Redis. No GPU, model, or running service required. `docker compose config` fails without a `.env` — that is deliberate, since starting without `SKILL_ID` would leave the skill open.

## Where the Code Lives

Two processes run the same package from opposite ends of Redis, and almost every module belongs to exactly one of them. Knowing which side a file is on tells you what constraints apply to it.

**Request side (`api`)** — bound by Alexa's ~8s limit, never touches Ollama. `main.py` holds the routes and the two gates; `skill.py` holds the intent handlers and the cross-turn state machine; `speech.py` chunks the answer; `progressive.py` sends the filler.

**Worker side** — no time pressure, owns the GPU. `worker.py` is the drain loop; `agent.py` assembles the prompt and decides about search; `ollama_client.py` streams; `search.py` retrieves.

**Shared** — `jobs.py` is the Redis boundary itself, and the only module both sides import for state; `config.py` is the single `Settings` object, cached, read from the environment or `.env`. `speech.py` is imported by both, which is exactly why `/chat` answers come back speech-formatted.

`deadline.py` is a monotonic budget passed down through generation. It survives from an earlier design where the Alexa deadline reached all the way into the model call; today only the worker's runaway backstop uses it. Read it that way rather than as evidence that generation is still on a clock.

## What Runs Where

This compose project owns exactly three services: `api`, `worker`, `redis`.

Two dependencies already exist on the ZBook and are **deliberately not in compose**:

- **Ollama**, running natively so it reaches the Quadro P2000 directly.
- **cloudflared**, an existing container with its own config and other ingress rules. `deploy/cloudflared-ingress.yml` is a *fragment* to merge into it, not a config to deploy. It stays on its own network and reaches `api` through the **published host port** — the two share no Docker network by deliberate choice.

`api` publishes on `0.0.0.0:8080`, and **LAN reachability is a design goal, not a side effect** — other services on the home network are meant to call this API directly. It also happens to be how cloudflared reaches it, since **one container cannot reach another container's `127.0.0.1`**; from inside that container the host is the bridge gateway, `172.17.0.1:8080`.

Do not "harden" this to loopback or to the docker bridge. It would break both consumers, and the security model here is the two request gates, not the bind address.

The `worker` uses `network_mode: host` on purpose. That lets it reach Ollama on `127.0.0.1:11434` so **Ollama never has to bind beyond loopback**. The alternative — binding Ollama to `0.0.0.0` and firewalling it — leaves an unauthenticated GPU endpoint one bad ufw rule away from the LAN. This is Linux-only, which is fine: it only ever runs on the ZBook. If you change this, `deploy/ollama-override.conf` must change with it.

## The Asynchronous Turn — the Core Design

Alexa fails an invocation if the endpoint doesn't respond within roughly **8 seconds**. Generation on a P2000 routinely exceeds that, so **generation is not on the request path at all**:

1. `api` verifies the request, pushes `{utterance, history}` onto a Redis list, and blocks for `first_wait_s` (5.5s) waiting for an answer.
2. `worker` pops the job and generates with **no deadline**.
3. If the answer lands inside the wait, it is spoken on that same turn. If not, the turn says *"still working — say continue"* and keeps the session open; a later turn collects the answer from Redis.

So Alexa is used strictly as speech-to-text in and text-to-speech out. **A slow answer costs an extra exchange, never a failed invocation.** `first_wait_s` is therefore a UX knob, not a correctness one — raising it past ~7s risks Alexa's limit, lowering it just means more deferrals.

Consequences worth preserving:

- **Answers are never shortened.** `num_predict` is `-1` (generate until the model stops) and the system prompt asks for a complete answer. `job_budget_s` (600s) is only a backstop against a wedged generation holding the single worker slot.
- **Long answers are chunked, not truncated.** Alexa rejects a response over 8000 characters of speech, so `split_for_speech` breaks the answer on sentence boundaries and `ContinueIntent` speaks the rest across turns. Two tests pin this and must keep passing: `test_long_answer_is_delivered_in_full_across_turns`, and `test_full_length_answer_is_delivered_verbatim_at_production_settings`, which drives a 25 000-character answer through real dispatch at the real 6000-char chunk size and asserts the spoken pieces reassemble into the exact original.
- **A new question supersedes a pending one** (`store.discard`), so a slow answer can't surface later attached to the wrong prompt.
- **Exactly one worker.** The GPU has room for one model and one KV cache, matching `OLLAMA_NUM_PARALLEL=1`. Scaling the worker up would only cause VRAM spill.
- **The worker never exits on a queue error.** It holds the only warmed copy of the model, so dying is the expensive option: the restart reloads gigabytes from cold, and under `restart: unless-stopped` an unreachable Redis becomes an endless restart loop serving nothing. `take()` and `publish()` are both guarded, and the loop waits `queue_poll_s` and retries. `tests/test_worker.py` pins this.

### The only four things that can shorten an answer

Audited; do not add a fifth without saying so here.

1. **The runaway backstop.** If generation hits `job_budget_s`, `to_speech(truncated=True)` trims to the last sentence boundary. This logs `answer CUT SHORT` at WARNING — if that ever appears in `docker compose logs worker`, raise `JOB_BUDGET_S`. It should never fire in normal use.
2. **URL stripping.** `to_speech` deletes URLs, because reading one aloud is useless. Deliberate, but it is content removal — revisit if a use case ever needs them spoken.
3. **`<think>` block stripping.** Small models sometimes narrate their reasoning before answering; `to_speech` drops anything between `<think>` tags. Content removal in the strict sense, but it removes preamble rather than answer. It matters if the model is ever swapped for one whose reasoning *is* the answer.
4. **`num_ctx` (4096).** An implicit ceiling on prompt-plus-response tokens, set by VRAM rather than by choice: the KV cache for this model costs roughly 112 KiB/token, so 4096 tokens is about 450 MiB on top of ~2 GB of weights. Raising it risks spilling to CPU, which is far worse than a long answer running out of room. In practice 4096 is several thousand words of speech, so it does not bind.

Everything else — chunking, whitespace collapsing, markdown stripping — preserves the text.

One transform is neither shortening nor cosmetic: **`&` is rewritten to the word "and"**. A stray ampersand makes Alexa reject the *entire* response, not just mangle it, so this is a correctness fix and not a style choice. It runs before whitespace is collapsed, so the padding it introduces doesn't survive. `test_speech.py` pins both it and the `<think>` case.

### Filling the silence

`progressive.py` covers the seconds a turn spends waiting on the queue. It sends a `VoicePlayer.Speak` directive to Alexa's directives API so the Echo says *"Let me think about that"* immediately, out of band from the response that turn eventually returns.

Two properties keep it from becoming a liability, and both should survive any edit: it is posted from a **daemon thread**, so it never adds latency to the turn it decorates, and every failure path — a missing directive endpoint, an absent access token, any `HTTPError` — is swallowed at DEBUG. Filler that breaks a real answer would be a bad trade. `PROGRESSIVE_RESPONSE=false` turns it off; nothing else changes when it is off.

## Two Front Doors, One Queue

- `POST /alexa/{token}` — Alexa. Token, then signature verification, then the deferred-turn dance and speech chunking.
- `POST /chat/{token}` — anything on the LAN. Token only; a LAN caller cannot produce an Amazon signature, which is the entire reason this route exists. Blocks up to `lan_wait_s` (300s) and returns the whole answer, because nothing here has an 8000-character speech limit. Optional `session` key gives multi-turn context via the same Redis history.

Both submit to the **same queue and the same single worker**, so they contend: a LAN call issued mid-Alexa-question waits its turn. That is intended — there is only one GPU.

One wart worth knowing: `/chat` answers are speech-formatted (markdown and URLs stripped by `to_speech`) because the worker is shared and does not know who asked. If a LAN consumer ever needs raw text, that formatting decision has to move from the worker to the caller.

## Redis Is Not Published

The ZBook runs **other, unrelated Redis instances**, so this project's Redis publishes no port at all. Two failure modes that avoids: a bind conflict on 6379, and — more dangerous — the worker silently connecting to somebody else's Redis and reading jobs that will never arrive.

Because the worker is on the host network it has no compose DNS, so it dials Redis by a **fixed address**, `172.28.0.10`, on the pinned `172.28.0.0/24` compose subnet. The `api` container is on that network normally and uses the name `redis`. Redis is reachable from the host and from containers attached to the `alexa-ollama` network, never from the LAN.

If that subnet ever clashes with something on the ZBook, change the `ipam` block **and** the worker's `REDIS_URL` together — they are a matched pair.

### The client must have no socket timeout

Every read this project makes is a blocking one: `BRPOP` in `take`, `BLPOP` in `collect`, the latter for as long as `lan_wait_s` (300s). A client-side socket timeout shorter than the command's own timeout aborts the read before the server ever answers, so `JobStore` passes `socket_timeout=None` explicitly.

**This is not the library default and must not be dropped.** redis-py 8 sets `DEFAULT_SOCKET_TIMEOUT` to 5s, and `from_url` omits the key from `connection_kwargs`, so `Connection.__init__` supplies it. With `queue_poll_s` also at 5s, the worker's `BRPOP` and the client's socket deadline expired together and the client lost every time — a completely healthy Redis presented as `TimeoutError: Timeout reading from socket` on every poll, forever. It cost a deployment. `redis-cli ping` kept working throughout, because `PING` returns instantly and never approaches the timeout; that divergence is the tell.

Passing it explicitly is also version-proof, since `None` was the default on redis-py 5, which this code was written against. `socket_connect_timeout` and `socket_keepalive` are set alongside it so a genuinely dead peer is still detected — that being the job the socket timeout would otherwise have done.

## State Lives in Redis, Not Session Attributes

History, queued jobs, and completed answers are all keyed in Redis with TTLs. Alexa session attributes hold only small scalars — `pending_job`, `pending_utterance`, `answer_job`, `chunk_index`. This is deliberate: a long answer or a few turns of history in session attributes would push the Alexa response past its size limit. Keep large values out of session attributes.

**History is keyed by user id, not session id.** Alexa mints a fresh session id on every invocation, so history keyed by it could not survive a single conversation — saying "open home ai" again always began from nothing, however recently you had been talking. Keyed by user it persists across sessions, bounded by `history_ttl_s` (1 hour) rather than by the session lifetime, so that TTL is now the knob for how long the assistant remembers. `_history_key` falls back to the session id if no user id is present, which pools nothing: better to lose continuity than to merge two people's conversations.

That persistence is why `AMAZON.StartOverIntent` exists. `LaunchHandler` deliberately does **not** clear history any more, so without an explicit way to forget, one bad exchange would follow the user into every later conversation until the TTL expired. Per-session scratch state is still reset on launch; only history survives.

Those four keys are the whole cross-turn state machine, and the split between the first two and the last two is the thing to understand: `pending_job` means *an answer is still being generated* and `answer_job` means *an answer exists and is partly spoken*. `ContinueIntent` checks them in that order — speak the next chunk if there is one, otherwise collect a job still running, otherwise say nothing is pending. `pending_utterance` is carried only so the user's question can be written into history alongside the answer, which arrives a turn or more later.

## Target Hardware (the ZBook)

Ubuntu 22.04, kernel 6.8. Quadro P2000, Pascal (SM 6.1). Driver 580.173.02.

**4096 MiB VRAM with ~752 MiB already resident** — Xorg, gnome-shell, an NX node, and AgentDVR (408 MiB). AgentDVR is a long-running service, so that memory is not coming back. **~3.3 GB usable is the binding constraint on model choice.**

Budget for weights *plus* KV cache: a ~3B model at Q4_K_M (~2.0 GB) leaves room for `num_ctx=4096`. Check resident size with `ollama ps`, not `ollama list` (which reports disk size and will mislead you). Watch `nvidia-smi` for spill — CPU fallback is slow enough to be felt even without a hard deadline.

**Ollama will spill even when the model fits, so `num_gpu` is set to 99.** Measured on the ZBook: left to its own estimator, Ollama put 22% of `llama3.2:3b` on the CPU while 1.3 GB of VRAM sat unused. The estimator is conservative because this GPU also drives a display. Asking for every layer takes it to `100% GPU` with room to spare. This is why a bare `ollama run llama3.2:3b` shows a CPU/GPU split while the worker does not — the split is the default, not a fault, and only the worker sends the option. If the model is ever changed for a larger one, this is the first setting to reconsider, since it now overrides Ollama's own fitting judgement.

The model is pinned resident rather than loaded per request: `keep_alive` is `-1` on every call, and the worker calls `client.warm()` at startup so the first real question doesn't pay the load cost — which on this hardware exceeds an entire Alexa turn. The cost of pinning is that the VRAM budget above is occupied continuously, which is the intended trade.

**`keep_alive` must serialise as a JSON number, never a string.** Ollama decodes it into a Go duration: a number is seconds, and any negative value means "never evict". A string takes the `time.ParseDuration` branch instead, which rejects `"-1"` for having no unit — and the whole request then fails with **400 Bad Request**, so the model never loads. This cost a deployment: `warm()` returns `False` on the 400 but nothing checks it, so the worker logged `failed to warm model`, announced `worker ready`, and answered every question with the fallback string. Because `respx` fakes Ollama, the tests could not see it; `test_keep_alive_is_a_number_not_a_string` now pins the type deliberately.

The same trap applies to any other duration Ollama accepts. If you add one, send a number or a properly united string like `"10m"` — never a bare numeric string.

Pascal caveats: no bf16, no meaningful flash-attention benefit. The 580 driver branch is the last NVIDIA line carrying Pascal forward; verify GPU offload still works before accepting a driver upgrade.

## Web Search (requirement #4)

Implemented as **retrieval by heuristic, not model-driven tool calling**: `search.needs_fresh_info` does a local keyword check, and on a hit the results are injected as a system message before a single generation pass.

Tool calling is now *technically* affordable — the 8s deadline no longer applies — but it is still two generation passes on a slow GPU, and 3B-class models call tools unreliably. Revisit only if the model or hardware changes; the tradeoff, not the deadline, is what settles it now.

## Security Posture

The tunnel makes a normally-loopback service internet-reachable, and **Ollama has no authentication of its own**. Three rules:

- The ingress rule in `deploy/cloudflared-ingress.yml` exposes only `/alexa`. Ollama's port is never routed. Adding an ingress rule that reaches `:11434` would hand anyone free use of the GPU.
- The `api` container publishes on `0.0.0.0:8080` intentionally: the LAN is a trusted consumer, alongside the tunnel. The security boundary is the two request gates, not the bind address. `/health` is the only unauthenticated route and discloses Redis up/down and nothing else.
- Every request passes two independent gates before anything is queued, **cheapest first**: the `ENDPOINT_TOKEN` path secret, then Amazon signature and timestamp verification via `WebserviceSkillHandler` (plus `SKILL_ID`, so envelopes from *other* people's skills are rejected too). `VERIFY_REQUESTS=false` is for offline tests only. `tests/test_endpoint.py` pins all of this — keep it passing.

### The endpoint token

**Alexa cannot send custom request headers**, so there is no `Authorization: Bearer` option for a custom skill. The secret rides as the last path segment instead: the skill endpoint is `https://host/alexa/<ENDPOINT_TOKEN>`.

Why it exists, given signatures are already verified: signature verification fetches a certificate chain and does an RSA verify, so unauthenticated traffic is *expensive*. The token is a constant-time string compare that drops junk before any of that. It is a cheap gate in front of verification, never a replacement — a correctly-tokenised but unsigned request is still rejected, and a test asserts exactly that.

Details that matter if you touch this:

- Rejections return **404**, not 401. A 401 tells a scanner it found the right path and needs only the credential.
- Comparison uses `secrets.compare_digest`. A test feeds a prefix and a superstring to catch a `startswith` creeping in.
- With a token configured, the bare `/alexa` path returns 404 too, so it can't be used as a bypass.
- **uvicorn's access log is disabled in `compose.yaml`** (`--no-access-log`) because it would write the token to disk on every request. If you re-enable it, the token leaks into the logs. The app's own log lines never include the path or the supplied value.
- Cloudflare still records the path in its request logs, so treat the token as rotatable: change `ENDPOINT_TOKEN`, restart `api`, update the skill endpoint.

## Alexa Interaction Model

`alexa/interaction-model.json` must be uploaded in the developer console; no code here deploys it. Two constraints shaped it:

- `ChatIntent` uses an `AMAZON.SearchQuery` slot. Amazon requires every **intent** sample for that slot to carry a carrier phrase, hence "ask {query}", "tell me {query}"; a bare `{query}` there fails the build. The one exception is a **slot sample**, the reply to a slot elicitation, and follow-ups are built on it:

  - Every turn that waits for a new question returns `Dialog.ElicitSlot` for `ChatIntent.query` (`skill._listen_for_question`). That covers the welcome, a finished answer, "start over", help, "didn't catch that" and "nothing pending". The slot's only sample is `{query}`, so the user's next sentence is taken whole, however it is worded. Without this, every follow-up had to start with one of the carrier phrases.
  - Turns waiting for "continue" ("still working", "say continue to hear the rest") do **not** elicit. Eliciting there would bias Alexa into hearing "continue" as a new question, which would supersede the pending answer.
  - `ElicitSlot` is legal only because the model declares a **dialog model** for `ChatIntent`. Its `delegationStrategy` is `SKILL_RESPONSE`, so Alexa never prompts on its own. Without the dialog model, Alexa rejects every response that carries the directive. `tests/test_interaction_model.py` pins three things: the dialog model, the bare slot sample, and that the names the code elicits exist in the model.
  - While a slot is being elicited, Alexa leans towards hearing any reply as its value, and Amazon doesn't document that "stop" or "start over" still reach their own intents then. So `ChatHandler` honours those exact replies when they arrive as a question (`_STOP_PHRASES`, `_START_OVER_PHRASES`). Only whole-utterance matches count: "how do I stop a dripping tap" still goes to the model.

  The carrier phrases remain for opening with a question in one breath ("Alexa, ask home ai what is …") and for asking a new question mid-"continue". At those points the sample list *is* the set of ways a question can be asked. Anything outside it falls to `AMAZON.FallbackIntent` and gets "Sorry, I didn't catch that". With only the handful of imperative carriers this started with, an ordinary question like "what is the capital of France" matched nothing at all, since no sample began with "what is". The list now covers the common question openers (what/who/where/when/why/how/which, plus explain, define, look up and friends). By ear, a miss is indistinguishable from an empty slot. Only the console's Skill I/O panel tells you whether `ChatIntent` or `AMAZON.FallbackIntent` was matched.
- `ContinueIntent` (plus `AMAZON.YesIntent`) is what makes deferral and chunking work. Removing it would strand any answer that misses its wait window.
- `AMAZON.StartOverIntent` is the only way to clear conversation history, which now outlives the session. Removing it would leave the TTL as the sole escape from a conversation that has gone wrong.

`skill._slot_value` reads both the modern `slotValue` field and the legacy `value`, so a change on Amazon's side can't silently turn every question into "I didn't catch that".

For the dialog model the order matters: **build the model first, then deploy the code.** Old code ignores a dialog model it doesn't use. New code returning `Dialog.ElicitSlot` to a model without one makes Alexa reject the response, on every turn in between.
