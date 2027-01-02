# Deploying to the GL752VW

A start-to-finish runbook for the GL752VW. Everything below runs **on the GL752VW** unless a step says otherwise.

This stack runs **beside** what's already on that machine (openHAB, MediaCMS and their own cloudflared tunnel) and shares nothing with them: its own compose project, network, Redis, port (8082), skill, endpoint token and tunnel hostname. Nothing here stops, edits or replaces anything that's already running.

## At a Glance

| Step | Where | What it proves |
|---|---|---|
| Before You Start | the M1, Homebox, the Alexa console | what this stack depends on exists |
| 1–6 | the GL752VW | the stack runs and reaches Homebox |
| 7 | the worker container | the M1 reads a sentence into valid JSON |
| 8 | the LAN | `/parse` works, and the wording check matches its baseline |
| 9 | the Alexa console | the interaction model is built and the endpoint is set |
| 10 | the tunnel | only `/alexa/<token>` is reachable from outside |
| 11 | the Echo Dot | every story, question and failure, as heard |

After those come the sections for day-to-day use: Operating It, When a Turn Goes Wrong, Updating, Rolling Back, and Failure Modes That Look Like Something Else.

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

`deploy/wording.txt` holds 74 sample sentences, each with what Alexa had just asked and what the sentence should be read as. They cover Indian and American wording for every story, setting a count, synonyms ("dahi"), an answer to each kind of question, an answer with something more, two requests in one sentence, and things Home Box doesn't do. The last twelve also say where the skill should end up, on nested and shared places. Run them all through the model:

```bash
docker compose exec -T api python -m homebox_alexa.wording < deploy/wording.txt
# ok: I bought two packets of milk and six eggs
# …
# MISMATCH expected=answer got=nothing : same place
#   read: {"answer": "", "places": [], "requests": []}
# …
# MISMATCH expected=add@which got=add@bedroom almirah : I kept the blanket in the almirah
#   read: {…}
# …
# 58/66 as expected
```

How it scores:

- Each line of `wording.txt` is `expected | asked | sentence`. It goes through `/parse`, so it **never writes to Homebox**.
- Most cases compare only the intents, never the items or places, so they stay true whatever is in the inventory. The model is told the household's place names, though, so a listing of a place you don't have may be read as a find: the cases name places most households have, and you can change one to a place of yours.
- **A place case** adds `@` and where the skill should end up: `add@store room almirah`, `list@store room`, or `add@which` when only a shared name ("the almirah") was said and the skill should ask which one. The check reads the household's places from Homebox (read only, and only when a case has `@`) and resolves the reading with the skill's own matcher. These twelve need their places in Homebox: Store Room › Almirah, Bedroom › Almirah, Kitchen › Open Almirah, an Attic in each of Store Room and Kitchen, and a Refrigerator, named in any case or spacing. If yours differ, edit the cases to your own places.
- A reading is scored the way the skill acts on it:
  - `answer` counts only after a follow-up question: *"Where…?"*, a which-one, *"Should I add it?"*, a unit clash, *"How much…?"*;
  - after one of the four open questions (*"What did you put away, use up, or want to find?"*, *"What else did you buy?"*, *"What else did you use up?"*, *"Anything else?"*), an answer is ignored, as the skill ignores it;
  - a place given for an item no request names counts as an add, or as a use after *"What else did you use up?"*, because that is what the skill does with it, but only for an item actually said. A reading of nothing but places for items never said, all one place, counts as a listing of that place;
  - an undo counts only if the sentence has a word for one ("undo", "forget", "wrong", "scratch that", "take it back", "galat", …);
  - an add the model left without a place, in a sentence where nothing else got one, is placed where the sentence says, if it names one place apart from its items and what it finds or lists. A name several places share ("the attic") scores `which`.
- Under each mismatch, `read:` is the whole reading, which is what a miss needs to be understood.
- It exits non-zero if any case was read differently.

**The baseline.** On `custom:qwen2.5:7b`, the check scores **58/66** (2026-12-19). All twelve place cases pass, and the eight misses are the ones below.

How it got there: the 54 intent cases scored 48/54. With the place cases added, runs scored 54, 58 and 59 out of 66. One miss in the 59/66 run was *"what do we have in the pantry"*, read as a find in a household with no Pantry; that line now says "the hall", which made it 60/66. Then, with no change to the code or the prompt, the household's own items and places changed, and with them what the model is told: two more lines missed, the last two below. So runs compare only on the same household. The last three scoring rules above came with the skill changes made for the 54/66 run's five place misses. These are the eight known misses:

| Sentence | Asked | Read as | On the Echo |
|---|---|---|---|
| brought one kg atta, kept it in the kitchen rack | What did you put away…? | an add with no place, and a find for atta | **Heard, mildly.** The add takes the kitchen rack from the sentence, so the atta is saved there, and then the skill also says where the atta is. |
| same place | Where are you keeping the butter? | nothing | Handled: the skill reads "same place" itself. |
| no, don't add it | …Should I add it? | nothing | Handled: a reply that starts with "no" is a no. |
| two | How many packets is a litre? | other | Handled: the number is read from the words. |
| about two hundred grams | How much rice did you use? | a use of 200 g of rice | Handled: an amount that restates the item answers the question. |
| all of it | How much rice did you use? | a use of all the rice | Handled, the same way. |
| the one in the pantry | The milk in the refrigerator or the pantry? | the answer "Pantry", and a find for milk | **Heard, mildly.** The pantry's milk is the one used, and then the skill also says where the milk is. |
| I kept the jam in the pantry, and where are the eggs | What did you put away…? | a place for the jam, and the eggs with no place; no find | **Heard.** The jam is put away (a pantry you don't have gets *"Should I add it?"* first), but "where are the eggs" gets no answer: ask it again. |

Five of the eight never reach your ears, because when the model reads no answer (or only restates the question's item), the skill tries the words themselves with the same rules stage 1 used. The other three cost an extra sentence or a question asked again; none saves anything wrong. Among the intent cases, exactly these eight missing is the expected result. **Any other mismatch is new**: read its `read:` line.

**Setting a count (2027-01-02) is a prompt change, gated like one.** It added a `set` intent, with one line in the prompt, and eight lines to `wording.txt`: five `set` lines, four of them from a real conversation where "the eggs count is 39" was saved as 39 more eggs each time, plus "used up one twenty eight eggs", "how many eggs are available", and an answer to *"How many eggs do you have now?"*. The 58/66 baseline above was measured before it. **Keep `set` only if every line that passed at 58/66 still passes**, on the same household. The new lines' own results become the new baseline. If an old line now fails, the prompt's `set` line is what changed: reword it or take it out, one step at a time, as for any prompt change.

**Run it again after any change of `LLM_MODEL` or of the prompt**, and add a line for any real sentence that was misread (see "When a Turn Goes Wrong" below). Another engine will miss different lines. A few mismatches are worth reading, not necessarily fixing: the inventory rules still check every place and item, everything saved is read back, and "undo that" takes back the whole sentence.

**Change the prompt one step at a time, and keep a step only if nothing that passed before now fails.** qwen2.5:7b is easily swayed by examples in its prompt. A longer prompt that named the open questions took it from 43 to 36. A single example of a place said in a second clause fixed the atta line but broke three others. Both were reverted.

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

This is the walkthrough on the Echo Dot. Each part below has the conversation to have and what to check. Go through it once after the first deployment, and repeat the relevant parts after any change.

**Before you start:**

- Step 10's three checks read **404, 400, 404**.
- **The writes are real.** Every add and use changes your Homebox. "Undo that" takes back only the last sentence, so the clean-up list at the end of this step covers the rest.
- **You can type instead of speaking.** The developer console's *Test* tab takes the same sentences: type `open home box`, then each line. It goes through the same interaction model and the same code, and its *Skill I/O* panel shows the request JSON, including the exact words Alexa passed on. Do 11.10 (walking away) on the Echo itself, because it depends on Alexa ending a session nobody answered.
- **The replies below are the code's exact words for the sample household the tests use:**

  | Place | What's in it |
  |---|---|
  | Kitchen › Refrigerator | Milk, 2 packets; Eggs, 6; Paneer, 0 (run out) |
  | Kitchen › Pantry | Rice, 1 kg |
  | Kitchen › Kitchen rack | nothing |
  | Bedroom › Almirah | nothing |
  | Guest room › Almirah | nothing |
  | Attic | Drill, 1 |

  Each part starts from that household as listed. Your places, items and numbers will differ, and so will any reply that depends on them. An item you don't have is *"I don't have any … recorded"*, and a place you don't have gets *"Should I add it?"*. Check the shape of each reply: what it asks, what it reads back, and what it saves. To hear them word for word, create this household in the web UI first, with the `Unit` field set to `packet` for milk and `kg` for rice, and delete it afterwards.
- **"One moment."** comes first whenever the model takes more than 1.5 s (`PROGRESSIVE_AFTER_S`). If it takes more than 5.5 s (`FIRST_WAIT_S`), you hear *"Still working on that. Say continue when you're ready."* Say **continue** (11.9). That's the design working, not a failure.
- **Every reply that waits for you ends in a question, or in "say continue".** If you say nothing, Alexa says its last line again once, then ends the session.
- **If a reply is wrong,** note the exact sentence and what was said back, and follow "When a Turn Goes Wrong" below.

### 11.1 Opening, Help and Closing

```text
You:   Alexa, open home box
Alexa: Home Box here. What did you put away, use up, or want to find?
You:   what can I say
Alexa: Tell me what you put away, like: I bought two packets of milk, in the fridge.
       Or what you used up, like: I finished the eggs. Or how many you have now,
       like: I have 30 eggs. You can ask what's in a place, or where something is.
       Say undo that to take back the last one, and stop when you're done.
       What did you put away, use up, or want to find?
You:   that's all
Alexa: Okay. Bye.
```

- [ ] The greeting is Home Box's, not another skill's.
- [ ] "help" and "what can I say to you" give the same help.
- [ ] "stop", "cancel", "that's all", "nothing else" and "done" each end the session with *"Okay. Bye."* when nothing was saved.

### 11.2 Putting Things Away

An item already in that place raises its count; a new one is saved:

```text
You:   I bought two packets of milk, kept them in the fridge
Alexa: Milk is now 4 packets, in the refrigerator. What else did you buy?
You:   a jar of jam in the pantry
Alexa: Saved 1 jar of jam, in the pantry. What else did you buy?
You:   that's all
Alexa: Saved 2 items. Bye.
```

No place said, then a place in your own words, then "same place":

```text
You:   I bought butter
Alexa: Where are you keeping the butter?
You:   in the fridge I think
Alexa: Saved 1 butter, in the refrigerator. What else did you buy?
You:   a jar of ghee
Alexa: Where are you keeping the ghee?
You:   same place
Alexa: Saved 1 jar of ghee, in the refrigerator. What else did you buy?
```

Two items, one question, a place for each:

```text
You:   I bought two packets of bread and six bananas
Alexa: Where are you keeping the bread and bananas?
You:   bread on the kitchen rack, bananas in the fridge
Alexa: Saved 2 packets of bread, in the kitchen rack. Saved 6 bananas, in the refrigerator.
       What else did you buy?
```

A place that doesn't exist, answered yes once and no once:

```text
You:   I put the suitcase in the loft
Alexa: I don't have a place called the loft. Should I add it?
You:   yes
Alexa: Saved 1 suitcase, in the loft. What else did you buy?
You:   I put the old fan in the shed
Alexa: I don't have a place called the shed. Should I add it?
You:   no, don't add it
Alexa: Where should the old fan go, then?
You:   the attic
Alexa: Saved 1 old fan, in the attic. What else did you buy?
```

A name two places share:

```text
You:   I kept my new saree in the almirah
Alexa: The bedroom almirah or the guest room almirah?
You:   the bedroom one
Alexa: Saved 1 saree, in the bedroom almirah. What else did you buy?
```

Units, converted and clashing:

```text
You:   half a kilo of rice in the pantry
Alexa: Rice is now 1.5 kilos, in the pantry. What else did you buy?
You:   I bought a litre of milk for the fridge
Alexa: You have milk in packets. How many packets is a litre?
You:   two
Alexa: Milk is now 4 packets, in the refrigerator. What else did you buy?
```

Not groceries, the same rules:

```text
You:   I've stored the two winter jackets in the attic
Alexa: Saved 2 winter jackets, in the attic. What else did you buy?
You:   kept the new screwdriver in the attic
Alexa: Saved 1 screwdriver, in the attic. What else did you buy?
```

- [ ] In the web UI there is still one Milk in the Refrigerator, now 4, not a second Milk.
- [ ] "Saved 2 items. Bye." counts what this session saved.
- [ ] The loft exists in the web UI after the yes. No shed was created after the no.
- [ ] New items carry a category tag the model chose (Groceries, Tools, Clothes, Jewellery, Household or Other). A wrong one is harmless: speech never uses it.
- [ ] Each of these again in your own words, the way you'd say it at home: "kept dahi in fridge", "brought one kg atta, kept it in the kitchen rack". The atta line costs one extra *"Where…?"*; see step 8.

### 11.3 Using Things Up

```text
You:   I finished the milk
Alexa: There's no milk left. It was in the refrigerator. What else did you use up?
You:   I used two eggs
Alexa: You have 4 eggs left, in the refrigerator. What else did you use up?
You:   I used ten eggs
Alexa: You only had 4 eggs, so there's none left. It was in the refrigerator.
       What else did you use up?
You:   we're out of ghee
Alexa: I don't have any ghee recorded. What else did you use up?
You:   I gave away the old drill
Alexa: There's no drill left. It was in the attic. What else did you use up?
```

No amount, for something stored by weight. Answer once with an amount and once with "all of it":

```text
You:   I used some rice
Alexa: How much rice did you use?
You:   about two hundred grams
Alexa: You have 0.8 kilos of rice left, in the pantry. What else did you use up?
You:   I used some more rice
Alexa: How much rice did you use?
You:   all of it
Alexa: There's no rice left. It was in the pantry. What else did you use up?
```

With milk in both the refrigerator and the pantry:

```text
You:   I used a packet of milk
Alexa: The milk in the refrigerator or the pantry?
You:   the one in the pantry
Alexa: There's no milk left. It was in the pantry. What else did you use up?
```

Saying how many there are now, whatever was recorded. The eggs are at 0 after the first conversation above:

```text
You:   the eggs count in the refrigerator is thirty nine
Alexa: You now have 39 eggs, in the refrigerator. Anything else?
You:   undo
Alexa: Undone. Eggs is back to 0. Anything else?
You:   update the eggs count
Alexa: How many eggs do you have now?
You:   thirty nine
Alexa: You now have 39 eggs, in the refrigerator. Anything else?
You:   I used up twenty eggs
Alexa: You have 19 eggs left, in the refrigerator. What else did you use up?
```

- [ ] A finished item stays in the web UI with quantity 0, in its place. It is not deleted or archived.
- [ ] "I used some eggs", for a counted item, takes 1 without asking: *"You have 5 eggs left, in the refrigerator."*
- [ ] A set replaces the count: the web UI shows exactly the number said, never that number added on.
- [ ] A number said with "used up" or "finished" is what's taken off, not everything.

### 11.4 Listing a Place

```text
You:   what all I have in my kitchen
Alexa: In the kitchen: 6 eggs, 2 packets of milk, and 1 kilo of rice. You've run out of paneer.
       Anything else?
You:   what's in the fridge
Alexa: In the refrigerator: 6 eggs and 2 packets of milk. You've run out of paneer. Anything else?
You:   what's in the almirah
Alexa: The bedroom almirah or the guest room almirah?
You:   the guest room one
Alexa: There's nothing recorded in the guest room almirah. Anything else?
```

- [ ] A place's listing includes the places inside it: the kitchen covers the refrigerator and the pantry.
- [ ] Run-out items are named separately.
- [ ] A place with more than 12 items (`LIST_LIMIT`) names 12, then *"and N more"*.

### 11.5 Finding

```text
You:   where is the drill
Alexa: The drill is in the attic. Anything else?
You:   do we have any paneer
Alexa: There's no paneer left. It was in the refrigerator. Anything else?
You:   how much rice is left
Alexa: You have 1 kilo of rice, in the pantry. Anything else?
You:   where did I keep my passport
Alexa: I don't have any passport recorded. Anything else?
```

- [ ] "do we have any atta left", "is there any dahi" and "any idea where the screwdriver went" are finds too.

### 11.6 Several Requests in One Sentence

They run in order, and one "undo that" takes the whole sentence back:

```text
You:   I finished the milk and bought two new packets
Alexa: There's no milk left. It was in the refrigerator. Milk is now 2 packets, in the refrigerator.
       What else did you buy?
You:   undo that
Alexa: Undone. Milk is back to 2 packets. Anything else?
```

An add and a find together:

```text
You:   I kept the jam in the pantry, and where are the eggs
Alexa: Saved 1 jam, in the pantry. You have 6 eggs, in the refrigerator. What else did you buy?
```

A question in the middle. What comes after the request that raised it waits, and runs once it's answered:

```text
You:   butter in the fridge, a jar of jam, and where's my drill
Alexa: Saved 1 butter, in the refrigerator. Where are you keeping the jam?
You:   the pantry
Alexa: Saved 1 jar of jam, in the pantry. The drill is in the attic. What else did you buy?
```

### 11.7 While a Question Waits

A find is answered and the question asked again. A new add has to wait, and help doesn't lose the question:

```text
You:   I bought butter
Alexa: Where are you keeping the butter?
You:   where is the drill
Alexa: The drill is in the attic. Where are you keeping the butter?
You:   oh and I got bread
Alexa: Let's finish this first. Where are you keeping the butter?
You:   help
Alexa: Tell me what you put away, … Where are you keeping the butter?
You:   no
Alexa: Okay, I've left that out. What did you put away, use up, or want to find?
```

A "no" with something more. The butter is left out, and the bread still gets saved:

```text
You:   I bought butter
Alexa: Where are you keeping the butter?
You:   no, leave the butter, but I got bread for the rack
Alexa: Okay, I've left that out. Saved 1 bread, in the kitchen rack. What else did you buy?
```

An answer with something more:

```text
You:   I bought butter
Alexa: Where are you keeping the butter?
You:   in the fridge, and I also got bread for the rack
Alexa: Saved 1 butter, in the refrigerator. Saved 1 bread, in the kitchen rack. What else did you buy?
```

- [ ] "put the two butter in the fridge", as the answer, saves the butter once, not twice.

### 11.8 Undo

```text
You:   undo that
Alexa: There's nothing to undo. Anything else?
You:   I bought butter and two jars of jam, both in the fridge
Alexa: Saved 1 butter and 2 jars of jam, in the refrigerator. What else did you buy?
You:   undo that
Alexa: Undone. I've taken out the butter and jam. Anything else?
```

A place created by "yes" goes too. If the loft is still there from 11.2, delete it in the web UI first, or use another made-up place:

```text
You:   I put the suitcase in the loft
Alexa: I don't have a place called the loft. Should I add it?
You:   yes
Alexa: Saved 1 suitcase, in the loft. What else did you buy?
You:   that's wrong
Alexa: Undone. I've taken out the suitcase. I've removed the place called the loft. Anything else?
```

After a use:

```text
You:   I used two eggs
Alexa: You have 4 eggs left, in the refrigerator. What else did you use up?
You:   undo
Alexa: Undone. Eggs is back to 6. Anything else?
```

- [ ] In the web UI the butter, the jam, the suitcase and the loft are gone, and the eggs are back to 6.
- [ ] Undo goes back one sentence only: a second "undo" right after says *"There's nothing to undo."*
- [ ] "Undo", "undo that" and "that's wrong" are the control words. Wording like "forget that" or "that was wrong, take it back" goes through the model, which reads it as undo.

### 11.9 A Slow Model

To make every sentence slow on purpose, set `FIRST_WAIT_S=0.5` in `.env` and run `docker compose up -d` (not `restart`). Put it back to `5.5` and run `docker compose up -d` again when you're done with 11.9 and 11.10.

```text
You:   I bought butter, it's in the fridge
Alexa: Still working on that. Say continue when you're ready.
You:   where is the drill
Alexa: I'm still working on your last one. Say continue first.
You:   continue
Alexa: Saved 1 butter, in the refrigerator. What else did you buy?
You:   continue
Alexa: There's nothing waiting. What did you put away, use up, or want to find?
```

While a question waits, a "yes" collects what you said, before it is ever read as a yes:

```text
You:   I put the suitcase in the loft
Alexa: I don't have a place called the loft. Should I add it?
You:   no, not the loft
Alexa: Still working on that. Say continue when you're ready.
You:   yes
Alexa: Where should the suitcase go, then?
```

- [ ] A new sentence never replaces the pending one: the butter is saved after the find was refused.
- [ ] "go on" and "carry on" work like "continue".

### 11.10 Walking Away

Do this on the Echo, with `FIRST_WAIT_S=0.5` still set from 11.9. Say an add, and when you hear *"Still working…"*, stay silent: Alexa asks once more, then the light ring goes off. Then, **within ten minutes**:

```text
You:   I bought butter, it's in the fridge
Alexa: Still working on that. Say continue when you're ready.
       (silence, until the Echo stops listening)
You:   Alexa, open home box
Alexa: Home Box here. Your last one wasn't saved: I bought butter, it's in the fridge.
       Should I finish it?
You:   yes
Alexa: Saved 1 butter, in the refrigerator. What else did you buy?
```

The same again, answering "no":

```text
Alexa: Home Box here. Your last one wasn't saved: I bought butter, it's in the fridge.
       Should I finish it?
You:   no
Alexa: Okay, I've left that out. What did you put away, use up, or want to find?
```

Walking away from a question brings the question back. With `FIRST_WAIT_S=0.5`, the question needs a "continue" first:

```text
You:   I bought butter
Alexa: Still working on that. Say continue when you're ready.
You:   continue
Alexa: Where are you keeping the butter?
       (silence, until the Echo stops listening)
You:   Alexa, open home box
Alexa: Home Box here. Your last one wasn't saved: I bought butter. Where are you keeping the butter?
You:   the fridge
Alexa: Saved 1 butter, in the refrigerator. What else did you buy?
```

The question once more, this time waiting **more than ten minutes** (`RESULT_TTL_S`) before opening it again:

```text
Alexa: Home Box here. Your last one wasn't saved: I bought butter. If you still want it, say it again.
```

- [ ] All four openings above. This also proves that Alexa's session-ended request carries the session attributes, which the tests can only assume. If it opens with the plain greeting instead, look for *"session ended with an unsaved sentence"* in `docker compose logs api`.
- [ ] Only Alexa ending the session leaves this note, and it lasts a day. Saying "stop" tells you straight away instead (11.11). A one-shot ("Alexa, ask home box …") doesn't read the note.

Now put `FIRST_WAIT_S` back to `5.5` and run `docker compose up -d`.

### 11.11 Stopping With Something Unsaved

```text
You:   a jar of jam in the pantry
Alexa: Saved 1 jar of jam, in the pantry. What else did you buy?
You:   I bought butter
Alexa: Where are you keeping the butter?
You:   stop
Alexa: Saved 1 item. Your last one wasn't saved. Bye.
```

- [ ] "that's all" in place of "stop" says the same. ("No" there answers the question instead: *"Okay, I've left that out."*, as in 11.7.)
- [ ] With nothing unsaved, "no" to *"What else did you buy?"* ends with the count: *"Saved 1 item. Bye."*

### 11.12 What It Doesn't Do

```text
You:   what's the weather today
Alexa: Sorry, I can only keep track of what's stored in the house.
       What did you put away, use up, or want to find?
You:   I need milk
Alexa: Sorry, I can only keep track of what's stored in the house.
       What did you put away, use up, or want to find?
```

"I need milk" is a shopping list, which Home Box doesn't keep.

### 11.13 One-Shots

```text
You:   Alexa, ask home box where the drill is
Alexa: The drill is in the attic. Anything else?
You:   Alexa, ask home box what's in the fridge
Alexa: In the refrigerator: 6 eggs and 2 packets of milk. You've run out of paneer. Anything else?
```

- [ ] The session stays open after a one-shot answer, so a follow-up needs no "Alexa, ask home box".
- [ ] "Alexa, ask home box I finished the eggs" and "Alexa, tell home box I put the rice in the pantry" work too.

### 11.14 When Something Is Down

**Homebox stopped.** On the GL752VW, run `cd ../homebox && docker compose stop`, then:

```text
You:   I bought butter, it's in the fridge
Alexa: I can't reach the inventory right now.
You:   where is the drill
Alexa: I can't reach the inventory right now.
You:   undo that
Alexa: There's nothing to undo. Anything else?
```

Then `docker compose start && cd ../homebox-alexa`, and say the butter sentence again: it's saved.

**The model failing.** Set `LLM_MODEL=custom:no-such-model` in `.env` and run `docker compose up -d`, then:

```text
You:   I bought butter
Alexa: I couldn't work that out just now. Try again in a moment.
You:   undo that
Alexa: There's nothing to undo. Anything else?
```

`docker compose logs worker` shows `job … failed: HTTP 404 …`. Put `LLM_MODEL` back and run `docker compose up -d`.

**The worker stopped.** Run `docker compose stop worker`, then:

```text
You:   I bought butter, it's in the fridge
Alexa: Still working on that. Say continue when you're ready.
You:   continue
Alexa: Still working on that. Say continue when you're ready.
You:   stop
Alexa: Your last one wasn't saved. Bye.
```

Then `docker compose start worker`. A queued sentence never expires, so the worker reads this one when it starts. Nothing is written, because the worker never writes to Homebox and nobody collects the result, which expires after ten minutes.

- [ ] In all three, the control words (stop, undo, continue) still answer.

### 11.15 Alongside Everything Else

- [ ] One add while MediaCMS is transcoding.
- [ ] One session with `LLM_MODEL` switched to a cloud engine (any id from the M1's `GET /v1/models`), including a deferred answer collected with "continue". Use 11.9's `FIRST_WAIT_S` setting if the engine is too fast to defer. Run the wording check against it, then switch back.
- [ ] From the Mac, step 8's `curl /parse/<token>` with the same sentence, against the local model and against a cloud engine. Compare `routed_via` and `seconds`.
- [ ] The invocation names don't collide. Say *"Alexa, open home ai"*, *"Alexa, open advanced home ai"* and *"Alexa, open home box"* a few times each, and check that each greeting comes from its own skill.

### Clean Up After the Walkthrough

In Homebox's web UI:

- delete the test items: the suitcase, old fan, saree, jackets, screwdriver, butter, jam, ghee, bread and bananas, or whatever you said instead;
- set milk, eggs, rice and the drill back to their real quantities;
- delete any place a "yes" created that you don't want, such as the loft.

On the GL752VW, check that `.env` has `FIRST_WAIT_S=5.5` and your real `LLM_MODEL`, and run `docker compose up -d` if either changed.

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

## When a Turn Goes Wrong

A wrong reply has three possible causes. Check them in this order, because each one feeds the next:

1. **What Alexa heard.** Speech-to-text is Alexa's, and a mishearing ("paneer" as "banner") looks like a bad reading. On the Echo, check the Alexa app: *More → Settings → Alexa Privacy → Review Voice History* shows what it heard. In the console's *Test* tab, the *Skill I/O* panel shows the request, and the words are the `text` slot's `value`. If the words are wrong, nothing here can fix it: say it again, more slowly, or in other words.

2. **What the model read.** Send the exact words, with what Alexa had just asked, through the same queue and worker. The question is what Alexa asked last, alone: *"Where are you keeping the butter?"*, not the *"Saved …"* before it. Use *"What did you put away, use up, or want to find?"* after the greeting. This reads the token inside the container, so it never reaches your shell history, and it never writes to Homebox:

   ```bash
   docker compose exec -T api python - <<'EOF'
   import json, httpx
   from homebox_alexa.config import get_settings
   s = get_settings()
   r = httpx.post(f"http://127.0.0.1:8080/parse/{s.endpoint_token}", timeout=s.lan_wait_s + 5,
                  json={"utterance": "brought one kg atta, kept it in the kitchen rack",
                        "asked": "What did you put away, use up, or want to find?"})
   print(json.dumps(r.json(), indent=2))
   EOF
   ```

   Look at the `reading`:
   - `answer` is the answer to the question asked;
   - `places` is a place for each item;
   - `requests` are the requests, in order, each with an `intent` and its `items` (name, quantity, unit, place) or a `target` for a list or find.

   A wrong intent, a lost place or a made-up item is the model's doing.

3. **What Home Box did with it.** `docker compose logs --since 10m worker api` shows the job (`read by <engine> in …s (N requests)`) and any Homebox failure. The web UI shows what was actually written. If the reading was right and the reply still wrong, that's a bug in the inventory rules. Note the sentence, what was asked, the reading and the reply.

**Then add the sentence to `deploy/wording.txt`**, as `expected | asked | sentence`, so the wording check covers it from now on. Commit it, and if a prompt change is tried for it, follow step 8's rule: one step at a time, and keep it only if nothing that passed before now fails.

## Updating

When new code is pushed, run this on the GL752VW, at a time nobody is talking to Home Box:

```bash
cd ~/Workspace/homeAI && git pull
cd homebox-alexa
git log --oneline -1                     # note it: it's what you'd roll back to next time
docker compose up -d --build             # rebuilds and recreates api and worker; Redis stays
docker compose ps                        # all three up
docker compose logs --tail 5 worker      # "worker ready, parsing via …"
docker compose exec -T api python -m homebox_alexa.wording < deploy/wording.txt
```

Then check three things that `git pull` can't do for you:

- **The interaction model.** If `git diff --stat <old-commit> HEAD -- alexa/` lists `interaction-model.json`, paste it and **Build Model** for each locale, as in step 9. Code and model deploy by different routes.
- **New settings.** `diff <(grep -o '^[A-Z_]*=' .env.example | sort) <(grep -o '^[A-Z_]*=' .env | sort)` lists any setting `.env.example` has and `.env` doesn't. Each has a default, so the stack runs without it, but read what it's for.
- **The wording check's score.** It should match step 8's baseline, unless the update says otherwise.

Then say a sentence or two on the Echo, from the part of step 11 the change touched.

## Rolling Back

If an update makes things worse, go back to the last commit that worked:

```bash
git log --oneline -10                    # find it
git switch --detach <good-commit>
docker compose up -d --build
```

If the interaction model changed between the two commits, paste the older `alexa/interaction-model.json` too. To come back to the latest code later, run `git switch home-box && git pull && docker compose up -d --build`, using `main` in place of `home-box` once the branch is merged. Homebox is untouched either way: rolling back the skill never changes the inventory.

## Failure Modes That Look Like Something Else

**Every turn says "I can't reach the inventory right now".** Homebox is down, `HOMEBOX_API_KEY` expired or is wrong, or the ufw rule from step 5 no longer matches the subnet. The check at the end of step 6 tells which.

**Every sentence says "I couldn't work that out just now", but stop, undo and continue work.** That's the model side: everything but the control words goes through it. Read the worker log line for that job (above).

**Every sentence needs "continue".** Either the worker is stopped, or the model takes longer than `FIRST_WAIT_S`. `docker compose ps` shows whether the worker is up, and its log shows how long each job took. On the local model, over 5.5 s usually means Ollama is loading the model cold: check `OLLAMA_KEEP_ALIVE=-1` on the M1. Also check that `FIRST_WAIT_S` wasn't left at step 11's `0.5`.

**One sentence that should work gets "Sorry, I didn't catch that."** (or *"…any items in that."*) The model read nothing Home Box could act on, or Alexa misheard the words. Work through "When a Turn Goes Wrong" with the exact words, and add the sentence to `deploy/wording.txt`.

**The greeting ends in "There was a problem with the requested skill's response".** The code is reachable before the interaction model's dialog model was built. Paste the model and **Build Model** for each locale.

**A new intent does nothing, and Alexa says "Sorry, I didn't catch that."** Code and the interaction model deploy by different routes. Until `alexa/interaction-model.json` is pasted and built for each locale, the utterance falls through to `AMAZON.FallbackIntent`. The console's Skill I/O panel shows which intent was matched.

**`queue unreachable` repeating while Redis is healthy.** A client-side socket timeout cutting the blocking read short. `JobStore` pins `socket_timeout=None` to prevent it; if it reappears after a dependency bump, check `docker compose exec worker python -c "from homebox_alexa.config import get_settings; from homebox_alexa.jobs import JobStore; print(JobStore(get_settings())._redis.connection_pool.make_connection().socket_timeout)"` prints `None`.

**Nothing works after a power cut.** If the M1 has FileVault on, nothing runs there until someone logs in; see `../../mac-llm/README.md`. Without it, only the control words answer.
