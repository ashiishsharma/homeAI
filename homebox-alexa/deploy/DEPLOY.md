# Deploying to the GL752VW

A start-to-finish runbook for the GL752VW. Everything below runs **on the GL752VW** unless a step says otherwise.

This stack runs **beside** what's already on that machine (openHAB, MediaCMS and their own cloudflared tunnel) and shares nothing with them: its own compose project, network, Redis, port (8082), skill, endpoint token and tunnel hostname. Nothing here stops, edits or replaces anything that's already running.

## Before You Start

Four things have to exist first, and they come from different places:

- **The M1 Pro's model pipeline.** Ollama and FreeLLMAPI running on the M1, with the local model registered as a custom provider and a unified key created. See `../../mac-llm/README.md`. `LLM_URL` and `LLM_API_KEY` come from there.
- **Homebox**, from `../../homebox/README.md` (step 2). `HOMEBOX_API_KEY` comes from it (step 3).
- **The skill**, created in the Alexa developer console: *Create Skill*, a custom model, hosted yourself, display name "Home Box". Copy its **Skill ID** from *Build → Endpoint*; it looks like `amzn1.ask.skill.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`. That ID is what stops a stranger who finds the tunnel from writing to your inventory with a hand-rolled Alexa envelope.
- **`ENDPOINT_TOKEN`**, generated here in step 4.

The machine itself:

- **A fixed IP** from the router, and a **wired** connection if possible. The tunnel and the LAN door both depend on it.
- **No suspend when the lid closes.** In `/etc/systemd/logind.conf` set `HandleLidSwitch=ignore` and `HandleLidSwitchExternalPower=ignore`, then `sudo systemctl restart systemd-logind`.
- `sudo systemctl enable docker`, or `restart: unless-stopped` won't help after a reboot.

## 1. Check the Ports

```bash
ss -ltn | grep -E ':(8082|3100)\b'     # must print nothing
```

openHAB normally holds 8080 and 8443, and MediaCMS holds 80. If 8082 or 3100 is taken, pick another free port and change it in this project's `compose.yaml` (and, for 3100, in the repo's `homebox/compose.yaml` and in `HOMEBOX_URL`).

## 2. Bring Up Homebox First

Follow `../../homebox/README.md`: start the stack, create the household account, turn registration off, and **create your places** in the web UI (Kitchen › Refrigerator, Kitchen › Pantry, Bedroom › Almirah, Attic, and so on). Home Box AI integration never creates a place on its own; it asks before adding one you name that doesn't exist.

## 3. Create the Homebox API Key

Home Box AI integration authenticates with an `hb_…` API key. Keys expire after **30 days** unless created with an explicit `expiresAt`, so create it with a far-future one. If your Homebox's profile page offers API keys, creating one there with that expiry is equivalent. Otherwise, from the GL752VW:

```bash
read -rp 'Homebox email: ' HB_USER; read -rsp 'Homebox password: ' HB_PASS; echo
SESSION=$(curl -s http://localhost:3100/api/v1/users/login \
  -H 'Content-Type: application/json' \
  -d "{\"username\": \"$HB_USER\", \"password\": \"$HB_PASS\"}" |
  python3 -c 'import json,sys; t=json.load(sys.stdin)["token"]; print(t if t.startswith("Bearer ") else "Bearer " + t)')
curl -s http://localhost:3100/api/v1/users/self/api-keys \
  -H "Authorization: $SESSION" -H 'Content-Type: application/json' \
  -d '{"name": "home-box-skill", "expiresAt": "2036-01-01T00:00:00Z"}'
unset HB_PASS SESSION
```

Copy the `token` from the reply (it starts with `hb_`). Note the expiry date somewhere you'll see it: when the key expires, every turn says "I can't reach the inventory right now", and the fix is a new key in `.env` followed by `docker compose up -d`.

## 4. Fill In `.env`

```bash
cd ~/Workspace/homeAI && git pull
cd homebox-alexa
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # a NEW ENDPOINT_TOKEN
$EDITOR .env      # SKILL_ID, the token, LLM_URL, LLM_API_KEY, LLM_MODEL, HOMEBOX_API_KEY
chmod 600 .env
```

`.env` is gitignored and must stay that way: this repository is public. `LLM_MODEL` must be the exact id the M1's FreeLLMAPI lists in `GET /v1/models`.

## 5. Let the API Reach Homebox Through the Firewall

The api container reaches Homebox through the host's published port 3100. A container reaching a port published by *another* compose project goes through the host's INPUT chain, and Docker doesn't route that around ufw the way it does for LAN clients. If `sudo ufw status` says active, allow this project's subnet to reach 3100 only. The network exists once the stack has been created, so run this after step 6 if needed:

```bash
docker network inspect homebox-alexa_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
sudo ufw allow from <that-subnet> to any port 3100 proto tcp
```

`docker compose down` deletes the network, and a recreated one can come back with a different subnet. If Homebox becomes unreachable after that, re-check the subnet and update the rule.

## 6. Start the Stack

```bash
docker compose config -q      # validates; also proves .env was found
docker compose up -d --build
docker compose ps
docker compose logs -f worker
```

Wait for `worker ready, parsing via http://<m1-lan-address>:3001/v1 (model custom:qwen2.5:7b)`. An `LLM_URL is not set` or `LLM_API_KEY is not set` line above it means every sentence will fail: fix `.env` and run `docker compose up -d`.

```bash
curl -s localhost:8082/health
# {"status":"ok","redis":true}

docker compose exec api python -c \
  "from homebox_alexa.main import hb; print(len(hb.places()), 'places')"
# 9 places  -- or whatever you created. A HomeboxUnavailable traceback means
# the key, the URL or the firewall rule from step 5.
```

## 7. Pipeline Smoke Test

This proves the M1 answers a real reading, with valid JSON, through FreeLLMAPI. It is not a timing gate; timing is measured later. It runs inside the worker container, so it uses the real prompt, schema and settings, and the same network path as the worker:

```bash
docker compose exec -T worker python - <<'EOF'
import json, time, httpx
from homebox_alexa.config import get_settings
from homebox_alexa.parsing import RESPONSE_FORMAT, build_messages, read_reply

s = get_settings()
sentence = "I bought two packets of milk and six eggs, both in the fridge"
asked = "What did you put away, use up, or want to find?"
places, items = ["Refrigerator", "Pantry", "Attic"], ["Milk", "Eggs", "Rice"]
body = {
    "model": s.llm_model,
    "messages": build_messages(sentence, asked, places, items),
    "response_format": RESPONSE_FORMAT,
    "temperature": 0,
    "stream": False,
}
print("POST", f"{s.llm_url}/chat/completions", "model:", s.llm_model)
started = time.monotonic()
r = httpx.post(f"{s.llm_url}/chat/completions", json=body,
               headers={"Authorization": f"Bearer {s.llm_api_key}"}, timeout=120)
print(r.status_code, f"{time.monotonic() - started:.1f}s",
      "X-Routed-Via:", r.headers.get("x-routed-via"),
      "X-Fallback-Trail:", r.headers.get("x-fallback-trail"))
try:
    content = r.json()["choices"][0]["message"]["content"]
except (ValueError, KeyError, IndexError, TypeError):
    raise SystemExit(f"FAILED, FreeLLMAPI said: {r.text[:600]}")
reading = read_reply(content)
if reading is None:
    raise SystemExit(f"OFF-SCHEMA, the worker would reject this reply:\n{content[:600]}")
print(json.dumps(reading.model_dump(), indent=2))
EOF
```

Check that:

- the status is 200 and a reading is printed with an empty `answer`, no `places`, and one `add` request holding two items (milk 2 packets, eggs 6, both in "Refrigerator"). It's checked with the worker's own validator, so `OFF-SCHEMA` means the worker would answer *"I couldn't work that out"* with this model;
- `X-Routed-Via` names the M1's Ollama custom provider.

Then repeat it once with a cloud model id, to prove switching is configuration only. Insert `-e LLM_MODEL=<a cloud id from /v1/models>` after `exec -T`. `X-Routed-Via` should now name that provider.

A `FAILED` line prints FreeLLMAPI's own error. A 404 that comes back in under a second, with no `X-Routed-Via`, never reached a provider. Two messages explain it:

- *"Model '…' is disabled or is not in the catalog"*: that id isn't switched on in the M1's FreeLLMAPI. Turn it on in the dashboard (and add the provider's key), or pick an id that `GET /v1/models` lists.
- *"No endpoint at POST …"*: `LLM_URL` in `.env` must end in `/v1`. Fix it and run `docker compose up -d`.

Free cloud tiers can be small. FreeLLMAPI's catalogue puts `gemini-2.5-flash` at about 20 requests a day, and `gemini-2.5-flash-lite` at about 1000, which is the better pick for testing.

## 8. The `/parse` Door, From the LAN

From the Mac or anything else on the LAN:

```bash
curl -s http://<gl752vw-lan-address>:8082/parse/<ENDPOINT_TOKEN> \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "in the fridge I think", "asked": "Where are you keeping the butter?"}'
# {"ok": true, "reading": {"answer": "Refrigerator", "places": [], "requests": []},
#  "routed_via": "...", "reason": "", "model_seconds": 2.4, "seconds": 2.5}
```

`asked` is optional: what the assistant had just asked, as a turn sends it with the sentence. Leave it out for a sentence said out of the blue. It goes through the same queue and worker as Alexa, with the household's place and item names, waits up to `LAN_WAIT_S`, and **never writes to Homebox**. To compare engines, change `LLM_MODEL` in `.env`, run `docker compose up -d`, and send the same sentence again. A 504 means the worker didn't finish within `LAN_WAIT_S`.

### Check the Wording

`deploy/wording.txt` holds over fifty sample sentences, each with what it should be read as: Indian and American wording for every story, synonyms ("dahi"), an answer to each kind of question, two requests in one sentence, and things Home Box doesn't do. Run them all through the model:

```bash
docker compose exec -T api python -m homebox_alexa.wording < deploy/wording.txt
# ok: what all I have in my kitchen
# MISMATCH expected=answer got=add : put the two butter in the fridge
# …
# 53/54 as expected
```

It compares the intents read, not the items, so it doesn't depend on what's in the inventory, and it never writes to Homebox. It exits non-zero if any case was read differently. **Run it after any change of `LLM_MODEL` or of the prompt**, and add a line for any real sentence that was misread. A few mismatches on a small local model are worth reading, not necessarily fixing: the inventory rules still check every place and item, everything saved is read back, and "undo that" takes back the whole sentence.

## 9. Finish the Skill (Alexa console)

- *Build → Interaction Model → JSON Editor*: paste `alexa/interaction-model.json`, then **Save** and **Build Model**, for **every locale** the skill has (en-US and en-IN, to match the Echo Dot). Its invocation name is `home box`.

  **Build the model before the endpoint can reach this code.** Most turns return `Dialog.ElicitSlot`, which Alexa rejects unless the model's dialog model is built. Alexa only reaches the code once the endpoint is set and the tunnel is wired, so deploying the containers first was harmless.
- *Build → Endpoint*: **HTTPS**, URL `https://homebox.example.com/alexa/<ENDPOINT_TOKEN>`. For the certificate, choose *"My development endpoint is a sub-domain of a domain that has a wildcard certificate from a certificate authority"*.
- *Distribution*: copy the text from `alexa/skill-manifest.example.json`: *One Sentence Description* from `summary`, *Detailed Description* from `description`, and the three *Example Phrases*. Upload `alexa/icon-108.png` and `alexa/icon-512.png`. They're teal and labelled "HOME BOX", unlike the other two skills' navy and purple icons. None of this is required to test a development skill.
- *Test*: enable testing in **Development**.

## 10. Wire the Tunnel

cloudflared already runs on the GL752VW with its own config and rules. `deploy/cloudflared-ingress.yml` is a fragment to **add** to that config, beside the rules already there. Don't edit or remove any existing rule. That file explains how to pick the address from cloudflared's network mode.

```yaml
  - hostname: homebox.example.com          # this skill's own, NEW hostname
    path: ^/alexa/[A-Za-z0-9_-]+$
    service: http://localhost:8082         # or the gateway address, per the fragment
```

It goes **above the final catch-all**. **The `path` line is load-bearing**: without it, `/parse/<token>`, which is gated by the token alone, would be on the internet. Never add a rule reaching Homebox (3100) or the M1's FreeLLMAPI (3001).

```bash
cloudflared tunnel route dns <existing-tunnel-name> homebox.example.com
docker restart <cloudflared>       # briefly interrupts everything behind this tunnel

curl -s -o /dev/null -w 'wrong token:  %{http_code}\n' -X POST -d '{}' https://homebox.example.com/alexa/wrong
curl -s -o /dev/null -w 'real token:   %{http_code}\n' -X POST -d '{}' https://homebox.example.com/alexa/<token>
curl -s -o /dev/null -w 'parse closed: %{http_code}\n' -X POST -d '{}' https://homebox.example.com/parse/<token>
# 404, 400, 404
```

**The 400 is the success signal.** The tunnel reached the service and the token was accepted, then Amazon signature verification rejected the unsigned body.

**A 422 on the third line means `/parse` is on the internet.** The request reached Home Box AI integration, which accepted the token and rejected the empty body, so the `path` rule isn't in effect. Close it before going on. Use the real token for this check, as above: with a wrong one, Home Box AI integration answers 404 itself, which looks the same as Cloudflare's 404. Two usual causes:

- **The tunnel is managed from the Cloudflare dashboard.** `docker inspect <cloudflared> --format '{{json .Config.Cmd}}'` shows `--token`, or the container has a `TUNNEL_TOKEN` variable. A dashboard-managed tunnel ignores any `config.yml`, and its hostnames are added in the dashboard, not with `tunnel route dns`. Go to Zero Trust → Networks → Tunnels → the tunnel → Configure → Public Hostname, edit this skill's hostname, and set **Path** to `^/alexa/[A-Za-z0-9_-]+$`. It applies without a restart.
- **The rule in `config.yml` lost its `path` line**, or another rule above it matches the same hostname without one (a second entry, or a `*.<domain>` wildcard). Fix it and restart cloudflared.

Re-run the three checks until they read 404, 400, 404.

## 11. On the Devices

Say *"Alexa, open home box"*. It should answer *"Home Box here. What did you put away, use up, or want to find?"* Then go through this list:

- [ ] The four stories on the Echo Dot, once with groceries and once with non-groceries (clothes in an almirah, a tool in the attic).
- [ ] Each story again in your own words, the way you'd say it at home ("what all I have in my kitchen", "kept dahi in fridge").
- [ ] Adding a two-item list.
- [ ] "Same place".
- [ ] An unknown place: answer yes once and no once.
- [ ] A free-worded answer to each kind of question: "in the fridge I think" to *"Where…?"*, "the guest room one" to a which-one, "yes, add it" to *"Should I add it?"*, a number to *"How many packets is a litre?"*, "about two hundred grams" to *"How much…?"*.
- [ ] Two requests in one sentence ("I finished the milk and bought two new packets"), then "undo that": both are taken back.
- [ ] One of the one-shots, such as *"Alexa, ask home box where the drill is"*.
- [ ] Using something up to zero, then finding it ("you're out").
- [ ] Listing a place that has run-out items.
- [ ] One add while MediaCMS is transcoding.
- [ ] One session with `LLM_MODEL` switched to a cloud engine, including a deferred answer collected with "continue".
- [ ] From the GL752VW, `curl /parse/<token>` with the same sentence, against the local model and a cloud engine.
- [ ] "Undo that" right after a two-item add.
- [ ] "Used some rice" for rice stored in kilos.
- [ ] Walking away. Say an add, hear *"Still working on that…"*, say nothing until the Echo stops listening, then *"Alexa, open home box"* within ten minutes. It should start *"Your last one wasn't saved: …"* and ask *"Should I finish it?"*; yes saves it. Do the same once while it's asking *"Where are you keeping…?"*. This also proves Alexa's session-ended request carries the session attributes, which the tests can only assume. If it opens with the plain welcome instead, look for *"session ended with an unsaved sentence"* in `docker compose logs api`.

A sentence that takes longer than `FIRST_WAIT_S` (5.5 s) answers *"Still working on that. Say continue when you're ready."* Say **continue** to collect it. That's the design working, not a failure.

**Check the invocation name doesn't collide** with the two other skills on the same Echo Dot. Say each invocation a few times and confirm each greeting.

## Operating It

```bash
docker compose logs -f worker      # which engine read each sentence, and failures
docker compose logs -f api         # Homebox problems
docker compose up -d               # after changing .env
docker compose up -d --build       # after pulling new code
docker compose exec -T api python -m homebox_alexa.wording < deploy/wording.txt   # after changing LLM_MODEL or the prompt
```

After changing `.env`, run `up -d`, **not `restart`**. A container keeps the environment it was created with, so `restart` silently ignores `.env` changes. That includes rotating `ENDPOINT_TOKEN`: change it, run `docker compose up -d`, update the console endpoint, and confirm the **old** token now returns 404 through the tunnel.

Worker log lines worth knowing:

- **`job … read by <provider/model> in …s (N requests)`**: normal. The provider names the engine that read the sentence; an answer to a question has 0 requests.
- **`job … failed: HTTP 401 …`**: `LLM_API_KEY` is wrong or was rotated in the M1's FreeLLMAPI.
- **`job … failed: unreachable …`**: the M1 is off or asleep, its address changed, or FreeLLMAPI isn't running there.
- **`job … failed: timeout`**: the model took longer than `JOB_BUDGET_S`. Usually Ollama loading the model cold; check `OLLAMA_KEEP_ALIVE=-1` on the M1.
- **`job … failed: malformed reply`**, or an `off-schema reply` warning: the engine ignored the JSON schema. Common with some cloud models; switch `LLM_MODEL`.

## Failure Modes That Look Like Something Else

**Every turn says "I can't reach the inventory right now".** Homebox is down, `HOMEBOX_API_KEY` expired or is wrong, or the ufw rule from step 5 no longer matches the subnet. The check at the end of step 6 tells which.

**Every sentence says "I couldn't work that out just now", but stop, undo and continue work.** That's the model side: everything but the control words goes through it. Read the worker log line for that job (above).

**The greeting ends in "There was a problem with the requested skill's response".** The code is reachable before the interaction model's dialog model was built. Paste the model and **Build Model** for each locale.

**A new intent does nothing, and Alexa says "Sorry, I didn't catch that."** Code and the interaction model deploy by different routes. Until `alexa/interaction-model.json` is pasted and built for each locale, the utterance falls through to `AMAZON.FallbackIntent`. The console's Skill I/O panel shows which intent was matched.

**`queue unreachable` repeating while Redis is healthy.** A client-side socket timeout cutting the blocking read short. `JobStore` pins `socket_timeout=None` to prevent it; if it reappears after a dependency bump, check `docker compose exec worker python -c "from homebox_alexa.config import get_settings; from homebox_alexa.jobs import JobStore; print(JobStore(get_settings())._redis.connection_pool.make_connection().socket_timeout)"` prints `None`.

**Nothing works after a power cut.** If the M1 has FileVault on, nothing runs there until someone logs in; see `../../mac-llm/README.md`. Without it, only the control words answer.
