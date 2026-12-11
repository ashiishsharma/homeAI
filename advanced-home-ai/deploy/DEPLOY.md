# Deploying to the ZBook

A start-to-finish runbook for the ZBook. The README covers the same ground more briefly; this file adds the ordering constraints, the verification checks, and the failure modes worth recognising.

Everything below runs **on the ZBook** unless a step says otherwise.

This stack runs **beside** other services on the ZBook and shares nothing with them: its own compose project, network, Redis, port (8081), skill, endpoint token and tunnel hostname. Nothing in these steps stops, edits or replaces anything that's already running.

## The Ordering Constraint

Three values have to exist before the stack is useful, and they come from different places:

- `LLM_API_KEY` comes **from FreeLLMAPI's dashboard**, so FreeLLMAPI has to be running and set up first.
- `SKILL_ID` comes **from the Alexa developer console**, so the skill has to be created before `.env` can be filled in properly.
- `ENDPOINT_TOKEN` is generated **here**, and the console needs it to form the endpoint URL.

The sequence that avoids backtracking is: FreeLLMAPI → create the skill (get the ID) → configure and start this stack → wire the tunnel → set the endpoint URL and upload the model → test.

Step 3's `/chat` check doesn't depend on Alexa at all. It's a complete end-to-end test of everything except Alexa and the tunnel.

---

## 0. FreeLLMAPI

FreeLLMAPI is its own stack in `../freellmapi/`, deployed and maintained separately. Follow `../freellmapi/README.md` until:

- `docker compose ps` there shows it **healthy**;
- at least one provider key is added (and not Cohere, whose terms forbid household use);
- you have copied the **unified key** from its Keys page;
- the `curl` check in that README returns an answer with an `X-Routed-Via` header.

Its port must be published on `0.0.0.0`, which is the default there. This stack's worker reaches it through the host, and a `127.0.0.1` bind would hide it.

## 1. Create the Skill (Alexa developer console)

At <https://developer.amazon.com/alexa/console/ask>, choose **Create Skill**: a custom model, hosted yourself, under the display name you've chosen. Then copy its **Skill ID** from *Build → Endpoint*. It looks like `amzn1.ask.skill.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`.

That ID is what stops a stranger who finds the tunnel from spending your LLM quota with a hand-rolled Alexa envelope, so set it properly rather than leaving it blank. It's this skill's own ID, never another skill's.

Leave the console open; you'll come back to it in step 5.

## 2. Prerequisites

```bash
docker --version && docker compose version
ss -ltn | grep -E ':8081\b'        # must print nothing: 8081 has to be free
docker ps                          # note the cloudflared container's name; step 4 needs it
sudo systemctl enable docker       # restart: unless-stopped only helps if Docker starts at boot
```

## 3. Configure and Start

```bash
cd ~/Workspace/homeAI && git pull
cd advanced-home-ai
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # a NEW ENDPOINT_TOKEN
$EDITOR .env                 # SKILL_ID, the token above, and LLM_API_KEY
chmod 600 .env
```

`.env` is gitignored and must stay that way: this repository is public. Then:

```bash
docker compose config        # validates; also proves .env was found
docker compose up -d --build
docker compose ps
```

`docker compose config` **failing without `.env` is deliberate**, not a bug. Starting without `SKILL_ID` would leave the skill open to any signed envelope.

Watch the worker come up:

```bash
docker compose logs -f worker
```

Wait for `worker ready, answering via http://host.docker.internal:3001/v1 (model auto:smart)`. If the line above it reads `LLM_API_KEY is not set`, every question will fail: fix `.env` and run `docker compose up -d`.

Confirm the worker can reach FreeLLMAPI through the host:

```bash
docker compose exec worker python -c \
  "import httpx; print(httpx.get('http://host.docker.internal:3001/api/ping', timeout=5).status_code)"
# 200
```

**If this times out while `curl localhost:3001/api/ping` on the host works, it's the host firewall.** A container reaching a port published by *another* compose project goes through the host's INPUT chain. Docker doesn't redirect that traffic around ufw the way it does for LAN clients. With ufw on default-deny incoming, it's dropped. Find this project's subnet and allow it to reach port 3001 only:

```bash
docker network inspect advanced-home-ai_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
sudo ufw allow from <that-subnet> to any port 3001 proto tcp
```

Then re-run the check. The rule stays valid while the network exists. `docker compose down` deletes the network, and a recreated network can come back with a different subnet. If the ping then times out again, re-check the subnet and update the rule.

Now the two checks that matter:

```bash
curl -s localhost:8081/health
# {"status":"ok","redis":true}

source .env
curl -s http://127.0.0.1:8081/chat/$ENDPOINT_TOKEN \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "how long should I boil an egg"}'
# {"answer": "...", "seconds": 3.1}
docker compose logs worker | tail -3    # "generated in ...s via <provider>/<model> ..."
```

**That second command is the real milestone.** It exercises the queue, the worker and FreeLLMAPI: everything except Alexa and the tunnel. The worker log names the provider and model that answered.

If the answer is *"The AI service isn't available right now…"*, the worker got no usable answer from FreeLLMAPI. The `LLM request failed` line in the worker log gives the cause:

- **401**: a wrong key.
- **429**: every enabled provider is rate limited. The fallback trail lists each one.
- **`unreachable`**: the worker never connected. See the firewall check above.

From the Mac, the same call over the LAN should also work, since the API is published on all interfaces by design:

```bash
curl -s http://zbook.lan:8081/chat/<token> \
  -H 'Content-Type: application/json' -d '{"utterance": "hello"}'
```

## 4. Wire the Existing Tunnel

cloudflared is **not** part of this compose project: it already runs on the ZBook with its own config and other ingress rules. `deploy/cloudflared-ingress.yml` is a fragment to **add** to that config, beside the rules already there. Don't edit or remove any existing rule.

Find the container, its config file, and its network mode, which decides the address to use:

```bash
docker ps                                    # the cloudflared container's name
docker inspect <cloudflared> --format '{{.HostConfig.NetworkMode}}'
docker inspect <cloudflared> --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{"\n"}}{{end}}'
```

- **`host`**: `http://localhost:8081` works.
- **anything else**: use the docker bridge gateway, normally `172.17.0.1`. `localhost` will *not* work, because inside a bridged container it is the container itself.

Add this to the config's `ingress:` list, **above the final catch-all**. Rules match top-down, so anything after `service: http_status:404` is unreachable.

```yaml
  - hostname: advanced-ai.example.com      # this skill's own, NEW hostname
    path: ^/alexa/[A-Za-z0-9_-]+$
    service: http://localhost:8081         # or the gateway address, per above
```

**The `path` line is load-bearing.** Without it the whole API is on the internet, including `POST /chat/<token>`, which is gated by the token alone. **Never add a rule that reaches port 3001** either: that would put FreeLLMAPI, and your provider quotas, on the internet.

```bash
cloudflared tunnel route dns <existing-tunnel-name> advanced-ai.example.com
docker restart <cloudflared>
```

Restarting cloudflared briefly interrupts every service behind the tunnel. Do it when that's acceptable.

Verify through the tunnel from anywhere:

```bash
# wrong token -> 404, indistinguishable from a path that doesn't exist
curl -s -o /dev/null -w 'wrong token: %{http_code}\n' -X POST -d '{}' \
  https://advanced-ai.example.com/alexa/wrong

# right token, unsigned body -> 400
curl -s -o /dev/null -w 'real token:  %{http_code}\n' -X POST -d '{}' \
  https://advanced-ai.example.com/alexa/<token>

# the LAN-only route must NOT be exposed -> 404
curl -s -o /dev/null -w 'chat blocked: %{http_code}\n' -X POST -d '{}' \
  https://advanced-ai.example.com/chat/<token>
```

**The 400 is the success signal.** It means the tunnel reached the service, the token was accepted, and Amazon signature verification then rejected the unsigned body.

## 5. Finish the Skill (console again)

- *Build → Interaction Model → JSON Editor*: paste `alexa/interaction-model.json`, then **Save** and **Build Model**, for **every locale** the skill has. Nothing in this repo deploys it for you. Its invocation name is `advanced home ai`.
- *Build → Endpoint*: choose **HTTPS** and set the URL to `https://advanced-ai.example.com/alexa/<ENDPOINT_TOKEN>`. For the certificate, select *"My development endpoint is a sub-domain of a domain that has a wildcard certificate from a certificate authority"*.
- *Distribution*: copy the text from `alexa/skill-manifest.example.json`: *One Sentence Description* from `summary`, *Detailed Description* from `description`, and the three *Example Phrases*. Upload `alexa/icon-108.png` and `alexa/icon-512.png`; the page won't save without icons. They're purple and labelled "ADVANCED", unlike the other skill's navy "Home AI" icons, so the two skills can be told apart in the Alexa app. None of this is required to test a development skill.

  Example phrases are validated: each must begin with the wake word and invocation name, and the rest must match a sample utterance in the model.

- *Test*: enable testing in **Development**, then say *"open advanced home ai"*. It should answer *"Advanced Home AI here. What would you like to ask?"* That greeting is how you know this skill opened, and not another one on the same device.

  Then check follow-ups. After an answer, ask something that starts with none of the sample phrases, for example *"and for a soft yolk"* after an egg question. It should be answered, not met with "Sorry, I didn't catch that". In the Skill I/O panel the request shows `ChatIntent` with `dialogState` `IN_PROGRESS`. Also check that *"stop"* still ends the session.

**Check the invocation name doesn't collide.** Another skill on the same Echo Dot is invoked with a phrase this one contains. Say each invocation a few times and confirm the greeting each time. If Alexa routes "advanced home ai" to the other skill, or the other way round, change this skill's invocation name, then re-upload and rebuild the model.

Expected first-run behaviour: a question that takes longer than `FIRST_WAIT_S` (5.5s) answers with *"I'm still working on that. Say continue when you're ready"*. Say **continue** to collect it. That's the design working, not a failure. A long answer is likewise spoken across turns, prompting *"Say continue to hear the rest."*

## 6. Operating It

```bash
docker compose logs -f worker      # where generation is observable
docker compose up -d               # after changing .env
docker compose up -d --build       # after pulling new code
```

After changing `.env`, run `up -d`, **not `restart`**. A container keeps the environment it was created with, so `docker compose restart` silently ignores `.env` changes. `up -d` recreates whichever containers' configuration changed.

Things worth watching for in the worker log:

- **`generated in …s via <provider>/<model>`**: normal. The provider tells you which free tier answered.
- **`LLM request failed after …s: HTTP 429 …`** with a fallback trail: every enabled provider is rate limited. Free tiers reset on their own schedules. Adding more providers in FreeLLMAPI widens the pool.
- **`LLM request failed after …s: HTTP 401`**: `LLM_API_KEY` is wrong or was rotated in FreeLLMAPI.
- **`LLM request failed after …s: unreachable`**: one of three causes:
  - FreeLLMAPI is down;
  - it's published on `127.0.0.1` instead of `0.0.0.0`;
  - the host firewall is dropping container-to-host traffic (see the check in step 3).
- **`answer CUT SHORT … by the provider's output cap`**: a model hit its own maximum output length. If it recurs, ask for shorter answers in `SYSTEM_PROMPT`.
- **`answer CUT SHORT … the stream ended early`**: the connection to FreeLLMAPI dropped mid-answer. The answer was trimmed to its last full sentence. An occasional one is a network or provider hiccup.
- **`answer CUT SHORT … backstop`**: the 600s runaway backstop fired. It should never appear; if it recurs, raise `JOB_BUDGET_S`.
- **`/health` returning 503**: Redis is down. The API is up but nothing can be queued.

To rotate the endpoint token: change `ENDPOINT_TOKEN` in `.env`, run `docker compose up -d`, and update the endpoint URL in the console. Then confirm through the tunnel that the **old** token now returns 404.

## Failure Modes That Look Like Something Else

**`docker compose config` fails.** Almost always a missing `.env`. That's deliberate.

**Every answer is "The AI service isn't available right now…".** Not a code fault: the worker reached the end of its request with no usable answer. Read the `LLM request failed` line for the status (see above). Check FreeLLMAPI's dashboard for which providers are exhausted or erroring.

**`queue unreachable` repeating while Redis is healthy.** `PING` returns instantly, whereas `BRPOP` blocks, so this is a client-side socket timeout cutting the blocking read short, not a connectivity fault. `JobStore` pins `socket_timeout=None` to prevent it. If this reappears after a dependency bump, check what `redis-py` defaults to:

```bash
docker compose exec worker python -c \
  "import redis; from advanced_home_ai.config import get_settings; from advanced_home_ai.jobs import JobStore; \
   print(redis.__version__, JobStore(get_settings())._redis.connection_pool.make_connection().socket_timeout)"
```

The timeout must print as `None`. Any number is shorter than `LAN_WAIT_S` and will break the `/chat` path even if the worker looks healthy.

**A new intent does nothing, and Alexa says "Sorry, I didn't catch that."** Code and the interaction model deploy by entirely different routes. `git pull` plus `docker compose up -d --build` ships the handler, but does nothing for the model. Until `alexa/interaction-model.json` has been pasted into the console and **Build Model** has *finished*, for each locale, the utterance falls through to `AMAZON.FallbackIntent`. The console's Skill I/O panel settles it: `request.intent.name` reads `AMAZON.FallbackIntent` while the model is stale.

**The greeting or every finished answer ends in "There was a problem with the requested skill's response".** Those turns carry `Dialog.ElicitSlot`, which Alexa accepts only if the model has its dialog model. The code was deployed ahead of the interaction model. Paste `alexa/interaction-model.json` and **Build Model** for each locale.

**A follow-up without a sample phrase gets "Sorry, I didn't catch that".** Either the model is stale (as above), or the follow-up came while the skill was waiting for "continue". Only turns that wait for a new question accept free-form speech.

**Alexa opens the wrong skill.** See the invocation-name check in step 5.

**Alexa says the skill is unresponsive.** If `/chat` works but Alexa doesn't, the problem is the tunnel, the endpoint URL or the token. If `/chat` also fails, it's the worker or FreeLLMAPI.

**Alexa rejects the whole response.** The response exceeded 8000 characters of speech, or contained a character Alexa refuses. Both are handled in `speech.py`; if you changed it, re-run the test suite.

**Answers are long-winded.** The default `SYSTEM_PROMPT` asks for complete answers, and a capable model may take that literally. Set a briefer `SYSTEM_PROMPT` in `.env` and run `docker compose up -d`. No code change is needed.
