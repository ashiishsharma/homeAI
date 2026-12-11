# Deploying to the ZBook

A start-to-finish runbook for `developer-HP-ZBook-15-G5`. The README covers the
same ground more briefly; this file adds the ordering constraints, the
verification checks, and the failure modes worth recognising.

Everything below runs **on the ZBook** unless a step says otherwise. The Mac
never exercises the GPU path, and the `worker` service uses host networking,
which is Linux-only — there is no way to run the full stack locally.

## The Ordering Constraint

Two values have to exist before the stack is useful, and they come from
opposite directions:

- `SKILL_ID` comes **from the Alexa developer console**, so the skill has to be
  created before `.env` can be filled in properly.
- `ENDPOINT_TOKEN` is generated **here**, and the console needs it to form the
  endpoint URL.

So the console and the ZBook are visited twice each. The sequence that avoids
backtracking is: create the skill (get the ID) → configure and start the stack
→ wire the tunnel → set the endpoint URL and upload the model → test.

Steps 3 and 4 do not depend on Alexa at all. If you want to prove the GPU path
works before dealing with the console, do those first — step 4's `/chat` check
is a complete end-to-end test of everything except Alexa.

---

## 1. Create the Skill (Alexa developer console)

At <https://developer.amazon.com/alexa/console/ask>: **Create Skill**, custom
model, provision your own hosting. Then copy the **Skill ID** from
*Build → Endpoint* — it looks like
`amzn1.ask.skill.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`.

That ID is what stops a stranger who finds the tunnel from driving your GPU
with a hand-rolled Alexa envelope, so it is worth setting properly rather than
leaving blank.

Leave the console open; you will come back to it in step 6.

## 2. Prerequisites

```bash
nvidia-smi                        # driver 580.x, Quadro P2000, and how much VRAM is already gone
docker --version && docker compose version
git --version
docker ps                         # note the cloudflared container's name — step 5 needs it
```

`nvidia-smi` is the one to read carefully. Roughly **752 MiB is already
resident** — Xorg, gnome-shell, an NX node, and AgentDVR — and AgentDVR is a
long-running service, so that memory is not coming back. What is left, about
**3.3 GB**, is the real budget for model weights plus KV cache.

Make sure both services survive a reboot:

```bash
sudo systemctl enable docker
```

The compose services are `restart: unless-stopped`, which only helps if the
Docker daemon itself starts at boot.

## 3. Ollama, Natively

Ollama runs on the host rather than in compose so it can reach the GPU
directly. The override file is what keeps it loopback-only and single-slot.

```bash
git clone https://github.com/ashiishsharma/homeAI.git ~/Workspace/homeAI
cd ~/Workspace/homeAI/llm

curl -fsSL https://ollama.com/install.sh | sh

sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo cp deploy/ollama-override.conf /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload && sudo systemctl restart ollama

ollama pull llama3.2:3b
```

Then verify three things, because each one is a distinct failure:

```bash
ollama ps
```

Read the **PROCESSOR** column. Note also that `ollama ps` reports *resident*
size — use it, not `ollama list`, which reports disk size and will mislead you
about VRAM.

At this point a CPU/GPU split such as `22%/78% CPU/GPU` is **expected and not a
fault**. Ollama's offload estimator is conservative on this card because it
also drives a display, and it will leave VRAM unused rather than commit it. The
worker corrects this by sending `num_gpu` (99, meaning every layer) on both its
warm-up and its generation calls; a bare `ollama run` sends no such option, so
it shows the default split. The check that matters is the one in step 4, after
the worker has warmed the model.

To confirm the correction independently of the stack:

```bash
curl -s http://127.0.0.1:11434/api/chat -d '{
  "model":"llama3.2:3b",
  "messages":[{"role":"user","content":"hi"}],
  "options":{"num_gpu":99,"num_ctx":4096},
  "keep_alive":-1,"stream":false}' > /dev/null
ollama ps      # PROCESSOR should now read 100% GPU
```

A genuine spill — one that persists *with* `num_gpu` set — means the model no
longer fits, and is worth acting on: CPU fallback is slow enough to feel even
without a hard deadline.

```bash
ss -tlnp | grep 11434
```

Must show `127.0.0.1:11434`, never `0.0.0.0`. Ollama has no authentication of
its own; the override keeps it on loopback, and the worker's host networking is
precisely what makes that possible.

```bash
nvidia-smi
```

Confirm headroom remains. A ~3B model at Q4_K_M is about 2.0 GB, leaving room
for `num_ctx=4096` (roughly 450 MiB of KV cache at ~112 KiB/token).

## 4. Configure and Start

```bash
cd ~/Workspace/homeAI/llm
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # the ENDPOINT_TOKEN
$EDITOR .env                 # paste the real SKILL_ID and the token above
chmod 600 .env
```

`.env` is gitignored and must stay that way. Then:

```bash
docker compose config        # validates; also proves .env was found
docker compose up -d --build
docker compose ps
```

`docker compose config` **failing without `.env` is deliberate**, not a bug —
starting without `SKILL_ID` would leave the skill open to any signed envelope.

Watch the worker come up:

```bash
docker compose logs -f worker
```

Wait for `model llama3.2:3b warmed and pinned in VRAM` followed by
`worker ready, waiting for jobs`. The warm-up pulls the model into VRAM at
startup so the first real question doesn't pay a load cost that exceeds an
entire Alexa turn.

**This is the placement check that counts**, because the worker's warm-up is
the first load that carries `num_gpu`:

```bash
ollama ps        # PROCESSOR must read 100% GPU
nvidia-smi       # llama-server should hold ~2.6 GB, with headroom left
```

If it still reads a CPU split here, the model is genuinely too big for what
the desktop and AgentDVR leave behind. Reclaim the ~317 MiB the desktop holds
with `sudo systemctl isolate multi-user.target`, or drop `NUM_CTX` to 2048,
which frees roughly 225 MiB of KV cache and still leaves far more context than
a spoken answer needs.

Now the two checks that matter:

```bash
curl -s localhost:8080/health
# {"status":"ok","redis":true}

source .env
curl -s http://127.0.0.1:8080/chat/$ENDPOINT_TOKEN \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "how long should I boil an egg"}'
# {"answer": "...", "seconds": 12.4}
```

**That second command is the real milestone.** It exercises the queue, the
worker, Ollama and the GPU — everything except Alexa and the tunnel. If it
returns an answer, the hard part is done. It blocks until the worker finishes
(up to `LAN_WAIT_S`, 300s), so a slow first response is expected, not a fault.

From the Mac, the same call over the LAN should also work, since the API is
published on all interfaces by design:

```bash
curl -s http://192.168.0.108:8080/chat/<token> \
  -H 'Content-Type: application/json' -d '{"utterance": "hello"}'
```

## 5. Wire the Existing Tunnel

cloudflared is **not** part of this compose project — it already runs on the
ZBook with its own config and other ingress rules. The rule in
`deploy/cloudflared-ingress.yml` is a fragment to merge, not a config to
deploy.

Find the container, its config file, and — the part that decides the address —
its network mode:

```bash
docker ps                                    # the cloudflared container's name
docker inspect <cloudflared> --format '{{.HostConfig.NetworkMode}}'
docker inspect <cloudflared> --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{"\n"}}{{end}}'
```

Query all of this from the host with `docker inspect`, not from inside the
container: the cloudflared image is minimal and ships without `ip`, and often
without a shell, so `docker exec <cloudflared> ip route` returns nothing useful.

The network mode determines what address the rule should point at:

- **`host`** — cloudflared shares the host's network namespace, so
  `http://localhost:8080` works and matches how any other host service in that
  config is already addressed.
- **anything else** — it needs the docker bridge gateway, normally
  `172.17.0.1`. `127.0.0.1` will *not* work: inside a bridged container that is
  the container itself, not the host.

  ```bash
  docker inspect <cloudflared> --format '{{range .NetworkSettings.Networks}}{{.Gateway}}{{"\n"}}{{end}}'
  ```

The ZBook's LAN IP works under either mode and is the robust fallback, since
`api` publishes on all interfaces by design.

Merge into that config's `ingress:` list, **above the final catch-all** (rules
match top-down; anything after `service: http_status:404` is unreachable):

```yaml
  - hostname: alexa.example.com          # your real hostname
    path: ^/alexa/[A-Za-z0-9_-]+$
    service: http://localhost:8080       # or the gateway address, per above
```

**The `path` line is load-bearing.** Without it the whole API is on the
internet, including `POST /chat/<token>` — which is gated by the token alone,
with no Amazon signature check, because a LAN caller cannot produce one. That
weaker gate is meant for the trusted LAN and must not be publicly reachable.
The regex admits `/alexa/<token>` and nothing else; everything else on that
hostname falls through to the catch-all. Never add a rule reaching `:11434`
either — that would hand anyone on the internet free use of the GPU.

```bash
cloudflared tunnel route dns <existing-tunnel-name> alexa.example.com
docker restart <cloudflared>
```

Verify through the tunnel from anywhere:

```bash
# wrong token -> 404, indistinguishable from a path that doesn't exist
curl -s -o /dev/null -w 'wrong token: %{http_code}\n' -X POST -d '{}' \
  https://alexa.example.com/alexa/wrong

# right token, unsigned body -> 400
curl -s -o /dev/null -w 'real token:  %{http_code}\n' -X POST -d '{}' \
  https://alexa.example.com/alexa/<token>

# the LAN-only route must NOT be exposed -> 404
curl -s -o /dev/null -w 'chat blocked: %{http_code}\n' -X POST -d '{}' \
  https://alexa.example.com/chat/<token>
```

**The 400 is the success signal.** It means the tunnel reached the service, the
token was accepted, and Amazon signature verification then rejected the
unsigned body — exactly the intended behaviour of the two gates.

## 6. Finish the Skill (console again)

- *Build → Interaction Model → JSON Editor*: paste `alexa/interaction-model.json`,
  then **Save** and **Build Model**. Nothing in this repo deploys it for you.
- *Build → Endpoint*: choose **HTTPS**, set the URL to
  `https://alexa.example.com/alexa/<ENDPOINT_TOKEN>`, and for the certificate
  select *"My development endpoint is a sub-domain of a domain that has a
  wildcard certificate from a certificate authority"*.
- *Distribution*: fill in the store listing, or the skill shows up in the
  Alexa app's *Your Skills → Dev* tab with no description and no example
  phrases. These fields live in the **skill manifest**, not the interaction
  model, so uploading the model does not populate them. Copy the text from
  `alexa/skill-manifest.example.json` — *One Sentence Description* from
  `summary`, *Detailed Description* from `description`, and the three
  *Example Phrases*. None of this is required to test a development skill,
  which is why it starts blank.

  Example phrases are validated: each must begin with the wake word and
  invocation name, and the remainder must actually match a sample utterance
  in the model. `Alexa, ask home ai what is the capital of France` works
  because `what is {query}` is a ChatIntent sample; it would be rejected if
  that sample were removed.

  The two icons are required before the *Distribution* page will save.
  `alexa/icon-108.png` and `alexa/icon-512.png` are committed for exactly
  this, and are uploaded through the console rather than referenced by URL —
  Amazon hosts them and fills in the manifest's icon URIs itself. They are
  plain placeholders, so replace them whenever you want something better.

- *Test*: enable testing in **Development**, then say
  *"open home ai"* followed by a question.

  Then check follow-ups. After an answer, ask something that starts with none
  of the sample phrases, for example *"and for a soft yolk"* after an egg
  question. It should be answered, not met with "Sorry, I didn't catch that".
  In the Skill I/O panel the request shows `ChatIntent` with `dialogState`
  `IN_PROGRESS`. Also check that *"stop"* still ends the session.

The invocation name is `home ai`, set in the interaction model. If Alexa
mishears it as a word rather than two letters, try `home a. i.` instead —
Amazon's convention is that an abbreviation meant to be spoken letter by letter
carries periods. Changing it means re-uploading the model and rebuilding.

Expected first-run behaviour: a question that takes longer than `FIRST_WAIT_S`
(5.5s) answers with *"I'm still working on that. Say continue when you're
ready"* — say **continue** to collect it. That is the design working, not a
failure. A long answer is likewise spoken across turns, prompting *"Say
continue to hear the rest."*

## 7. Operating It

```bash
docker compose logs -f worker      # where generation is observable
docker compose restart api         # after changing .env
docker compose up -d --build       # after pulling new code
```

Things worth watching for in the worker log:

- **`answer CUT SHORT`** at WARNING — the runaway backstop fired. It should
  never appear in normal use; if it recurs, raise `JOB_BUDGET_S`.
- **`failed to warm model`** — Ollama isn't reachable on `127.0.0.1:11434`.
  Check `systemctl status ollama` and that the worker still has
  `network_mode: host`.
- **`/health` returning 503** — Redis is down; the API is up but nothing can be
  queued.

To rotate the endpoint token: change `ENDPOINT_TOKEN` in `.env`, run
`docker compose restart api`, and update the endpoint URL in the console.
Cloudflare records the request path in its own logs, so treat the token as
rotatable rather than permanent.

## Failure Modes That Look Like Something Else

**`docker compose config` fails.** Almost always a missing `.env`. Deliberate.

**Worker can't reach Redis.** It dials a fixed address, `172.28.0.10`, because
host networking gives it no compose DNS. If that subnet clashes with something
else on the ZBook, change the `ipam` block in `compose.yaml` **and** the
worker's `REDIS_URL` together — they are a matched pair. Note that this
project's Redis publishes no port at all, since the ZBook runs other Redis
instances and the worker connecting to one of those would look like jobs
silently vanishing.

**The worker container restarts in a loop.** Read the traceback, not just the
last line — there are usually two independent faults stacked up. A
`redis.exceptions.TimeoutError` or `ConnectionError` out of `store.take()` is
the queue: the worker is on the host network and dials `172.28.0.10` literally,
so check that address is reachable from the host. A `400 Bad Request` from
`/api/chat` is Ollama rejecting the payload — historically caused by
`keep_alive` being sent as a string. The worker no longer dies on queue errors,
so a restart loop now means something the loop cannot catch.

**`queue unreachable` repeating while `redis-cli -h 172.28.0.10 ping` returns
`PONG`.** The network is fine and the address is right; do not go looking for a
subnet clash. `PING` returns instantly, whereas `BRPOP` blocks — so this is a
client-side socket timeout cutting the blocking read short, not a connectivity
fault. `JobStore` pins `socket_timeout=None` to prevent it. If this reappears
after a dependency bump, check what `redis-py` is defaulting to:

```bash
docker compose exec worker python -c \
  "import redis; from alexa_ollama.config import get_settings; from alexa_ollama.jobs import JobStore; \
   print(redis.__version__, JobStore(get_settings())._redis.connection_pool.make_connection().socket_timeout)"
```

It must print `None` for the timeout. Any number is shorter than `LAN_WAIT_S`
and will break the `/chat` path even if the worker looks healthy.

**Every answer is "Sorry, I couldn't come up with an answer for that."** The
worker is running but generation is failing. `warm()` logs `failed to warm
model` and returns `False`, which nothing checks, so the worker still reports
`worker ready` — that line does not mean the model loaded. Look above it for
the warm-up traceback.

**A new intent does nothing, and Alexa says "Sorry, I didn't catch that."**
Code and the interaction model deploy by entirely different routes, and this is
the one failure where that matters. `git pull` plus `docker compose up -d
--build` ships the handler; it does nothing whatsoever for the model. Until
`alexa/interaction-model.json` has been pasted into the console's JSON Editor
and **Build Model** has *finished*, Alexa cannot match the new intent, so the
utterance falls through to `AMAZON.FallbackIntent` — which speaks the same line
an empty slot would, giving you no hint that the model is the problem.

Rebuild **per locale**: building `en-US` changes nothing for a device set to
`en-IN`. The Skill I/O panel settles it, since `request.intent.name` reads
`AMAZON.FallbackIntent` while the model is stale and the real intent name once
the rebuild lands. This is what broke `AMAZON.StartOverIntent` when it was
added, with the code already correctly deployed.

**The greeting or every finished answer ends in "There was a problem with the
requested skill's response".** Those turns carry `Dialog.ElicitSlot`, which
Alexa accepts only if the model has its dialog model. The code was deployed
ahead of the interaction model. Paste `alexa/interaction-model.json` and
**Build Model** for each locale.

**A follow-up without a sample phrase gets "Sorry, I didn't catch that".**
Either the model is stale (as above), or the follow-up came while the skill was
waiting for "continue". Only turns that wait for a new question accept
free-form speech.

**Alexa says the skill is unresponsive.** Distinguish two cases: if `/chat`
works but Alexa doesn't, the problem is the tunnel, the endpoint URL or the
token. If `/chat` also fails, it is the worker or Ollama.

**Alexa rejects the whole response.** The response exceeded 8000 characters of
speech, or contained a character Alexa refuses. Both are handled in
`speech.py`; if you changed it, re-run the test suite.

**Everything is slow.** Check `ollama ps` for CPU spill first, then `nvidia-smi`
for something new taking VRAM — AgentDVR's footprint can grow.
