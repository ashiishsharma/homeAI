# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Ignore `.idea/` and its contents entirely.

## What This Is

An Alexa voice agent. Alexa does speech-to-text and text-to-speech; the answers come from capable cloud language models, reached through **FreeLLMAPI**: a separate, standalone stack (`../freellmapi/`) that pools the free tiers of many providers behind one OpenAI-compatible endpoint and fails over between them. A Cloudflare tunnel connects Alexa to this service.

The Alexa skill is invoked as **"advanced home ai"**. It shares the household's Echo Dot with another, unrelated skill, so its greeting names itself ("Advanced Home AI here…") — the only way to tell by ear which skill opened.

**Questions and recent conversation history leave the house**: they go to whichever third-party provider FreeLLMAPI routes to. Nothing in this project should claim otherwise — the skill manifest's description says so explicitly.

## Two Machines

This checkout lives on a **macOS** workstation. The system runs on a **separate Linux box**, the ZBook, under `~/Workspace/homeAI/advanced-home-ai`, cloned from `github.com/ashiishsharma/homeAI`. FreeLLMAPI, the tunnel and the Echo Dot's endpoint all live there.

The local venv is built from Homebrew's `python3.14` (`python3.11` is no longer installed on the Mac). The containers run 3.11 (`python:3.11-slim`); `requires-python` is `>=3.10`.

## Commands

```bash
python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # setup
.venv/bin/python -m pytest -q                                    # all tests
.venv/bin/python -m pytest tests/test_skill.py -q                # one file
.venv/bin/python -m pytest -q -k chunk                           # by name
.venv/bin/python -m ruff check --fix src tests                   # lint

docker compose up -d --build      # full stack (needs .env; see README)
docker compose logs -f worker     # where generation is observable
```

Tests are hermetic: `respx` fakes FreeLLMAPI's SSE stream, `fakeredis` fakes Redis. No network, key or running service required. `docker compose config` fails without a `.env` — that is deliberate, since starting without `SKILL_ID` would leave the skill open.

## Where the Code Lives

Two processes run the same package from opposite ends of Redis, and almost every module belongs to exactly one of them. Knowing which side a file is on tells you what constraints apply to it.

**Request side (`api`)** — bound by Alexa's ~8s limit, never talks to the LLM. `main.py` holds the routes and the two gates; `skill.py` holds the intent handlers and the cross-turn state machine; `speech.py` chunks the answer; `progressive.py` sends the filler.

**Worker side** — no time pressure. `worker.py` is the drain loop; `agent.py` assembles the prompt, decides about search, and turns the client's outcome into speech; `llm_client.py` streams from FreeLLMAPI; `search.py` retrieves.

**Shared** — `jobs.py` is the Redis boundary itself, and the only module both sides import for state; `config.py` is the single `Settings` object, cached, read from the environment or `.env`. `speech.py` is imported by both, which is exactly why `/chat` answers come back speech-formatted.

`deadline.py` is a monotonic budget passed down through generation. Today only the worker's runaway backstop uses it; read it that way rather than as evidence that generation is on a UX clock.

## What Runs Where

This compose project (`advanced-home-ai`) owns exactly three services: `api`, `worker`, `redis`. It shares nothing with any other compose project on the ZBook: the project name alone keeps containers, images, network and volumes separate, so there is deliberately no `container_name:` and no explicitly named network or pinned subnet.

Two dependencies are **deliberately not in compose**:

- **FreeLLMAPI**, its own stack in `../freellmapi/`, so it outlives any one consumer. The worker reaches it through its published host port as `http://host.docker.internal:3001/v1` (`LLM_URL` in `.env`, with `extra_hosts: host.docker.internal:host-gateway`). Two conditions have to hold:
  - FreeLLMAPI must be published on `0.0.0.0`, which is its `HOST_BIND` default there. Bound to `127.0.0.1`, it would be invisible from this container.
  - The host firewall must let this project's subnet reach port 3001. A container reaching another project's published port goes through the host's INPUT chain, which Docker doesn't route around ufw the way it does for LAN traffic.

  `deploy/DEPLOY.md` step 3 checks both and gives the ufw rule.
- **cloudflared**, an existing container with its own config and other ingress rules. `deploy/cloudflared-ingress.yml` is a *fragment* to merge into it, not a config to deploy. It reaches `api` through the **published host port**.

`api` publishes host port **8081** (8080 inside the container): another Alexa stack on the ZBook already holds 8080. It is published on `0.0.0.0` and **LAN reachability is a design goal, not a side effect** — other services on the home network call `/chat` directly, and cloudflared reaches it the same way. Do not "harden" this to loopback or to the docker bridge; it would break both consumers, and the security model here is the two request gates, not the bind address.

The worker is on the compose network like everything else, and reaches Redis by name.

## The Asynchronous Turn — the Core Design

Alexa fails an invocation if the endpoint doesn't respond within roughly **8 seconds**. A cloud model usually answers well inside that, but not always: `auto:smart` picks for quality rather than speed, a failover across exhausted providers adds hops, and a long answer takes time to stream. So **generation is not on the request path at all**:

1. `api` verifies the request, pushes `{utterance, history}` onto a Redis list, and blocks for `first_wait_s` (5.5s) waiting for an answer.
2. `worker` pops the job and generates with **no deadline**.
3. If the answer lands inside the wait, it is spoken on that same turn. If not, the turn says *"still working — say continue"* and keeps the session open; a later turn collects the answer from Redis.

So Alexa is used strictly as speech-to-text in and text-to-speech out. **A slow answer costs an extra exchange, never a failed invocation.** `first_wait_s` is therefore a UX knob, not a correctness one — raising it past ~7s risks Alexa's limit, lowering it just means more deferrals.

Consequences worth preserving:

- **Answers are never shortened by choice.** The request sends no `max_tokens` (`test_nothing_in_the_request_caps_the_answer_length` pins it), and the system prompt asks for a complete answer. `job_budget_s` (600s) is only a backstop against a wedged generation holding the single worker slot.
- **Long answers are chunked, not truncated.** Alexa rejects a response over 8000 characters of speech, so `split_for_speech` breaks the answer on sentence boundaries and `ContinueIntent` speaks the rest across turns. Two tests pin this and must keep passing: `test_long_answer_is_delivered_in_full_across_turns`, and `test_full_length_answer_is_delivered_verbatim_at_production_settings`, which drives a 25 000-character answer through real dispatch at the real 6000-char chunk size and asserts the spoken pieces reassemble into the exact original.
- **A new question supersedes a pending one** (`store.discard`), so a slow answer can't surface later attached to the wrong prompt.
- **Exactly one worker.** Nothing local limits concurrency any more; one is kept because it is the simplest thing that serves one household, and because every request spends free-tier rate limits that a second worker would only burn faster.
- **The worker never exits on a queue error** or on configuration it can't fix itself: under `restart: unless-stopped` an unreachable Redis would become an endless restart loop serving nothing. `take()` and `publish()` are both guarded, and the loop waits `queue_poll_s` and retries. A missing `LLM_API_KEY` is logged at ERROR at startup instead of crashing. `tests/test_worker.py` pins both.

### A failure is not a truncation

`LLMClient.stream_chat` returns a `Completion` that distinguishes three outcomes, because each is said and logged differently:

- **complete** — spoken as is;
- **truncated** — cut short by the backstop (`reason="deadline"`), by the provider's output cap (`reason="length"`), or by the stream ending without FreeLLMAPI's `[DONE]` marker (`reason="incomplete"`); the text that arrived is spoken, trimmed to its last sentence;
- **failed** — no usable answer: a rejected key (401), every free quota exhausted (429), a router error chunk, or FreeLLMAPI unreachable. Alexa says *"The AI service isn't available right now. Please try again in a little while."* (`speech.UNAVAILABLE`), and the worker logs the status with FreeLLMAPI's `X-Fallback-Trail`. Any partial text is not spoken.

Keep these apart. Logging an outage as `CUT SHORT … raise JOB_BUDGET_S` sends the reader after the wrong knob, and speaking the generic `FALLBACK` (*"Sorry, I couldn't come up with an answer for that"*) wrongly suggests the question was the problem. With free tiers, quota exhaustion late in the day is the expected failure, not a rare one.

Every answered request logs the provider and model that answered, from FreeLLMAPI's `X-Routed-Via` header.

### The only five things that can shorten an answer

Audited; do not add a fifth without saying so here.

1. **The runaway backstop.** If generation hits `job_budget_s`, `to_speech(truncated=True)` trims to the last sentence boundary and the worker logs `answer CUT SHORT … backstop` at WARNING. If that ever appears, raise `JOB_BUDGET_S`. It should never fire in normal use.
2. **URL stripping.** `to_speech` deletes URLs, because reading one aloud is useless. Deliberate, but it is content removal — revisit if a use case ever needs them spoken.
3. **Reasoning removal.** A reasoning model's separate `delta.reasoning_content` is never collected, and `to_speech` drops anything between `<think>` tags for models that put reasoning inline. Removes preamble rather than answer.
4. **The provider's output cap.** Each upstream model has its own maximum output length, and FreeLLMAPI passes it through as `finish_reason: "length"`. The client marks that truncated, and the worker logs `answer CUT SHORT … by the provider's output cap`. If it recurs, ask for shorter answers in `SYSTEM_PROMPT` — there is no request parameter that raises a provider's cap.
5. **A stream cut off before `[DONE]`.** FreeLLMAPI always ends a stream with `[DONE]`. If the connection drops first, the client marks the answer truncated (`reason="incomplete"`), so it is trimmed to its last full sentence rather than spoken mid-word as if complete. The worker logs `answer CUT SHORT … the stream ended early`.

Everything else — chunking, whitespace collapsing, markdown stripping — preserves the text. A *failed* request is not on this list because it doesn't shorten an answer, it replaces one: any partial text is discarded in favour of the "unavailable" line, as above.

One transform is neither shortening nor cosmetic: **`&` is rewritten to the word "and"**. A stray ampersand makes Alexa reject the *entire* response, not just mangle it, so this is a correctness fix and not a style choice. It runs before whitespace is collapsed, so the padding it introduces doesn't survive. `test_speech.py` pins both it and the `<think>` case.

### Filling the silence

`progressive.py` covers the seconds a turn spends waiting on the queue. It sends a `VoicePlayer.Speak` directive to Alexa's directives API so the Echo says *"Let me think about that"* immediately, out of band from the response that turn eventually returns.

Two properties keep it from becoming a liability, and both should survive any edit: it is posted from a **daemon thread**, so it never adds latency to the turn it decorates, and every failure path — a missing directive endpoint, an absent access token, any `HTTPError` — is swallowed at DEBUG. Filler that breaks a real answer would be a bad trade. `PROGRESSIVE_RESPONSE=false` turns it off; nothing else changes when it is off.

## Two Front Doors, One Queue

- `POST /alexa/{token}` — Alexa. Token, then signature verification, then the deferred-turn dance and speech chunking.
- `POST /chat/{token}` — anything on the LAN. Token only; a LAN caller cannot produce an Amazon signature, which is the entire reason this route exists. Blocks up to `lan_wait_s` (300s) and returns the whole answer, because nothing here has an 8000-character speech limit. Optional `session` key gives multi-turn context via the same Redis history.

Both submit to the **same queue and the same single worker**, so they contend: a LAN call issued mid-Alexa-question waits its turn.

One wart worth knowing: `/chat` answers are speech-formatted (markdown and URLs stripped by `to_speech`) because the worker is shared and does not know who asked. If a LAN consumer ever needs raw text, that formatting decision has to move from the worker to the caller.

## Redis Is Not Published

The ZBook runs **other, unrelated Redis instances**, so this project's Redis publishes no port at all. Two failure modes that avoids: a bind conflict on 6379, and — more dangerous — a service silently connecting to somebody else's Redis and reading jobs that will never arrive. Both `api` and `worker` reach it by name (`redis://redis:6379/0`) on this project's own network; it is never reachable from the host or the LAN.

### The client must have no socket timeout

Every read this project makes is a blocking one: `BRPOP` in `take`, `BLPOP` in `collect`, the latter for as long as `lan_wait_s` (300s). A client-side socket timeout shorter than the command's own timeout aborts the read before the server ever answers, so `JobStore` passes `socket_timeout=None` explicitly.

**This is not the library default and must not be dropped.** redis-py 8 sets `DEFAULT_SOCKET_TIMEOUT` to 5s, and `from_url` omits the key from `connection_kwargs`, so `Connection.__init__` supplies it. With `queue_poll_s` also at 5s, the worker's `BRPOP` and the client's socket deadline expire together and the client loses every time — a completely healthy Redis presents as `TimeoutError: Timeout reading from socket` on every poll, forever. `redis-cli ping` keeps working throughout, because `PING` returns instantly and never approaches the timeout; that divergence is the tell.

Passing it explicitly is also version-proof. `socket_connect_timeout` and `socket_keepalive` are set alongside it so a genuinely dead peer is still detected — that being the job the socket timeout would otherwise have done.

## State Lives in Redis, Not Session Attributes

History, queued jobs, and completed answers are all keyed in Redis with TTLs. Alexa session attributes hold only small scalars — `pending_job`, `pending_utterance`, `answer_job`, `chunk_index`. This is deliberate: a long answer or a few turns of history in session attributes would push the Alexa response past its size limit. Keep large values out of session attributes.

**History is keyed by user id, not session id.** Alexa mints a fresh session id on every invocation, so history keyed by it could not survive a single conversation — saying "open advanced home ai" again would always begin from nothing. Keyed by user it persists across sessions, bounded by `history_ttl_s` (1 hour), so that TTL is the knob for how long the assistant remembers. `_history_key` falls back to the session id if no user id is present, which pools nothing: better to lose continuity than to merge two people's conversations.

That persistence is why `AMAZON.StartOverIntent` exists. `LaunchHandler` deliberately does **not** clear history, so without an explicit way to forget, one bad exchange would follow the user into every later conversation until the TTL expired. Per-session scratch state is still reset on launch; only history survives.

Those four keys are the whole cross-turn state machine, and the split between the first two and the last two is the thing to understand: `pending_job` means *an answer is still being generated* and `answer_job` means *an answer exists and is partly spoken*. `ContinueIntent` checks them in that order — speak the next chunk if there is one, otherwise collect a job still running, otherwise say nothing is pending. `pending_utterance` is carried only so the user's question can be written into history alongside the answer, which arrives a turn or more later.

## FreeLLMAPI

Three settings connect the worker to it: `LLM_URL` (default `http://host.docker.internal:3001/v1`), `LLM_API_KEY` (the unified key from FreeLLMAPI's dashboard) and `LLM_MODEL` (default `auto:smart`; `auto:fast` trades quality for speed). The request is plain OpenAI chat completions with `stream: true` and nothing else.

Its own deployment, provider keys, the providers whose terms forbid household use, backups and upgrades are all in `../freellmapi/README.md`. It is pinned to a release tag there, never `:latest`, because this project depends on its routing behaviour.

Answer length and tone are governed by `SYSTEM_PROMPT`. The default asks for complete, plain spoken prose; a capable model may take "do not abbreviate" literally and run to several "continue" turns, and the prompt is the place to fix that — not a token cap.

## Web Search

Implemented as **retrieval by heuristic, not model-driven tool calling**: `search.needs_fresh_info` does a local keyword check, and on a hit DuckDuckGo results (`ddgs`) are injected as a system message before a single generation pass.

The models behind FreeLLMAPI call tools far more reliably than a small local model would, so tool calling is now a real option. What it still costs is two generation passes per searched question — double the free-tier rate-limit spend and a longer wait before the first word. Revisit if the keyword heuristic is found to miss or over-trigger.

## Security Posture

The tunnel makes a LAN service internet-reachable. Three rules:

- The ingress rule in `deploy/cloudflared-ingress.yml` exposes only `/alexa/<token>`. **FreeLLMAPI's port 3001 is never routed**: it is single-user, guarded only by its dashboard login and unified key, and an ingress rule reaching it would hand anyone on the internet the provider keys' quota.
- The `api` container publishes on `0.0.0.0:8081` intentionally: the LAN is a trusted consumer, alongside the tunnel. The security boundary is the two request gates, not the bind address. `/health` is the only unauthenticated route and discloses Redis up/down and nothing else.
- Every request passes two independent gates before anything is queued, **cheapest first**: the `ENDPOINT_TOKEN` path secret, then Amazon signature and timestamp verification via `WebserviceSkillHandler` (plus `SKILL_ID`, so envelopes from *other* people's skills are rejected too). `VERIFY_REQUESTS=false` is for offline tests only. `tests/test_endpoint.py` pins all of this — keep it passing.

`LLM_API_KEY` and `ENDPOINT_TOKEN` live only in the ZBook's `.env`, which is gitignored. This repository is public.

### The endpoint token

**Alexa cannot send custom request headers**, so there is no `Authorization: Bearer` option for a custom skill. The secret rides as the last path segment instead: the skill endpoint is `https://host/alexa/<ENDPOINT_TOKEN>`. This skill has its own token, never shared with any other skill.

Why it exists, given signatures are already verified: signature verification fetches a certificate chain and does an RSA verify, so unauthenticated traffic is *expensive*. The token is a constant-time string compare that drops junk before any of that. It is a cheap gate in front of verification, never a replacement — a correctly-tokenised but unsigned request is still rejected, and a test asserts exactly that.

Details that matter if you touch this:

- Rejections return **404**, not 401. A 401 tells a scanner it found the right path and needs only the credential.
- Comparison uses `secrets.compare_digest`. A test feeds a prefix and a superstring to catch a `startswith` creeping in.
- With a token configured, the bare `/alexa` path returns 404 too, so it can't be used as a bypass.
- **uvicorn's access log is disabled in `compose.yaml`** (`--no-access-log`) because it would write the token to disk on every request. If you re-enable it, the token leaks into the logs. The app's own log lines never include the path or the supplied value.
- Cloudflare still records the path in its request logs, so treat the token as rotatable: change `ENDPOINT_TOKEN`, run `docker compose up -d`, update the skill endpoint. **Not `docker compose restart`**: a restarted container keeps the environment it was created with, so the old token would stay valid and the new one would 404. The same goes for any `.env` change, `SYSTEM_PROMPT` included.

## Alexa Interaction Model

`alexa/interaction-model.json` must be uploaded in the developer console; no code here deploys it. Its invocation name is **`advanced home ai`**. Because another skill on the same Echo Dot is invoked as a phrase this one contains, check in testing that Alexa routes each to the right skill; if it doesn't, the invocation name has to change, and that means re-uploading and rebuilding the model.

Two constraints shaped the model:

- `ChatIntent` uses an `AMAZON.SearchQuery` slot. Amazon requires every **intent** sample for that slot to carry a carrier phrase, hence "ask {query}", "tell me {query}"; a bare `{query}` there fails the build. The one exception is a **slot sample**, the reply to a slot elicitation, and follow-ups are built on it:

  - Every turn that waits for a new question returns `Dialog.ElicitSlot` for `ChatIntent.query` (`skill._listen_for_question`). That covers the welcome, a finished answer, "start over", help, "didn't catch that" and "nothing pending". The slot's only sample is `{query}`, so the user's next sentence is taken whole, however it is worded. Without this, every follow-up had to start with one of the carrier phrases.
  - Turns waiting for "continue" ("still working", "say continue to hear the rest") do **not** elicit. Eliciting there would bias Alexa into hearing "continue" as a new question, which would supersede the pending answer.
  - `ElicitSlot` is legal only because the model declares a **dialog model** for `ChatIntent`. Its `delegationStrategy` is `SKILL_RESPONSE`, so Alexa never prompts on its own. Without the dialog model, Alexa rejects every response that carries the directive. `tests/test_interaction_model.py` pins three things: the dialog model, the bare slot sample, and that the names the code elicits exist in the model.
  - While a slot is being elicited, Alexa leans towards hearing any reply as its value, and Amazon doesn't document that "stop" or "start over" still reach their own intents then. So `ChatHandler` honours those exact replies when they arrive as a question (`_STOP_PHRASES`, `_START_OVER_PHRASES`). Only whole-utterance matches count: "how do I stop a dripping tap" still goes to the model.

  The carrier phrases remain for opening with a question in one breath ("Alexa, ask advanced home ai what is …") and for asking a new question mid-"continue". At those points the sample list *is* the set of ways a question can be asked. Anything outside it falls to `AMAZON.FallbackIntent` and gets "Sorry, I didn't catch that", which by ear is indistinguishable from an empty slot. Only the console's Skill I/O panel tells you whether `ChatIntent` or `AMAZON.FallbackIntent` was matched.
- `ContinueIntent` (plus `AMAZON.YesIntent`) is what makes deferral and chunking work. Removing it would strand any answer that misses its wait window.
- `AMAZON.StartOverIntent` is the only way to clear conversation history, which outlives the session. Removing it would leave the TTL as the sole escape from a conversation that has gone wrong.

A new intent ships by two separate routes: the handler with `docker compose up -d --build`, the model only by pasting it into the console and **Build Model**, per locale. Deploying the code alone leaves Alexa unable to match the intent, which sounds exactly like "Sorry, I didn't catch that".

For the dialog model the order matters: **build the model first, then deploy the code.** Old code ignores a dialog model it doesn't use. New code returning `Dialog.ElicitSlot` to a model without one makes Alexa reject the response, on every turn in between.

`skill._slot_value` reads both the modern `slotValue` field and the legacy `value`, so a change on Amazon's side can't silently turn every question into "I didn't catch that".
