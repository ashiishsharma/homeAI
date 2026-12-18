# Home Box AI integration: a voice-run household inventory on Homebox

Amended by `2026-12-18-home-box-free-wording-design.md` (free wording): where they disagree, that one wins.

Status: approved (2026-12-16). Stage 1 only. This plan file is the working copy, and the same text is posted at `homeAI/home-box-plan.md` and `docs/superpowers/specs/2026-12-12-home-box-design.md`. (The finished advanced-home-ai plan that used to be in this file is preserved in `homeAI/advanced-home-ai-plan.md`.)

## Why

The goal of this repo is a household assistant ("keeping inventory of items and recalling them for the user is one part of the story"). Home Box AI integration is the inventory part, and it covers everything stored in the house: groceries, tools, clothes, jewellery, and so on. You tell Alexa what you bought and where you put it, tell it when something is used up, and ask what's in a place or where something is. The records live in [Homebox](https://github.com/sysadminsmedia/homebox), a self-hosted inventory app, so they can also be browsed and edited in its web UI.

## The four stories (yours)

1. **Adding.** "I bought grocery items. I invoke 'Alexa, Home Box'. It asks me what item I bought. One by one I tell it about each item and where I'm storing it. The items get stored in Homebox with the details provided."
2. **Using up.** "I remove or exhaust one item. I invoke 'Alexa, Home Box'. It asks me what item to remove. I tell it, and the item is removed from Homebox."
3. **Listing a place.** "I'm going shopping. I ask 'Alexa, Home Box' what items are available in the refrigerator, and I'm told."
4. **Finding.** "I'm searching for an item. I ask 'Alexa, Home Box' about its location and availability, and I get the details of the item, including whether it's available or not."

## Goals, non-goals, anti-goals

**Goals.**
- All four stories work by voice on the Echo Dot.
- Natural sentences work, including short lists ("two packets of milk and six eggs, both in the fridge").
- A slow model never fails an Alexa turn. It costs one "say continue", as in the other two skills.
- The model behind the pipeline can be swapped by configuration alone. By default it's the local Ollama model; for testing, it can be any engine FreeLLMAPI offers, including cloud ones.

**Non-goals for stage 1:**
- photo entry through [homebox-companion](https://github.com/Duelion/homebox-companion), which is stage 2;
- expiry dates, a shopping list, barcodes;
- reaching Homebox from outside the house;
- more than one household;
- performance tuning, since timing is measured later;
- safety features, such as keeping valuables like jewellery out of spoken answers. These come in the next stage. The Echo answers only your voice, and nobody else in the house uses it.

**Anti-goals (a failure even if it technically works):**
- Silent wrong saves: a misheard item stored without you hearing what was stored.
- Duplicate clutter: "milk" stored as a new item every time it's bought.
- A hard-wired model: switching between the local model and a cloud engine must never need a code change.
- Coupling to the existing skills. Home Box AI integration must not depend on the ZBook, on `llm/` or on `advanced-home-ai/`, and must not touch openHAB or MediaCMS on its host.

## Decisions already made

| Decision | Made by |
|---|---|
| Homebox holds the data. homebox-companion is deferred to stage 2. | you |
| **Home Box AI integration covers everything stored in the house**, not just groceries: groceries, tools, clothes and jewellery, in places like the kitchen rack, the refrigerator, almirahs and the attic. One set of rules applies to every item. | you |
| When an item runs out it **stays in Homebox with quantity 0**. That lets Home Box AI integration say "you're out of milk; it was in the refrigerator", and a place listing can name what's run out. Partial use lowers the count. | you |
| Homebox and the skill run on the **GL752VW** (Ubuntu 22.04, i7-6700HQ, 16 GB, Docker). It already runs openHAB, MediaCMS and its own cloudflared tunnel. | you |
| Sentences are understood by a model on the **M1 Pro** (16-inch 2021 MacBook Pro, 16 GB). It stays at home permanently as a server and runs Ollama natively. Ollama listens on the LAN. | you |
| **Every Home Box AI integration model call goes through the M1 Pro's FreeLLMAPI**, which is already deployed and used only by Home Box AI integration. The local Ollama model is added to it as a custom provider. Going through FreeLLMAPI lets you test the same pipeline against cloud engines just by changing the model setting. advanced-home-ai stays on the ZBook's FreeLLMAPI, unchanged. | you |
| Cloud routing is acceptable. If FreeLLMAPI falls back, or a cloud model is chosen, the sentences go to that provider. No guards against it are built. | you |
| **No backup model.** Home Box AI integration never uses the ZBook's Ollama or the ZBook's FreeLLMAPI. | you |
| **Build the pipeline now and measure timing later.** It is not a gate. | you |
| **Units that don't match:** convert the ones that can be converted (grams ↔ kilos, ml ↔ litres). If no unit is said, assume the stored unit and read it back ("Rice is now 2 kilos"). Ask only on a real clash: "You have milk in packets. How many packets is a litre?" | you |
| **Removing:** "finished", "out of", "remove", "gave away", "threw away" and "used up" set the quantity to 0. A stated amount ("used two eggs") subtracts that amount. With no amount ("used some rice", "used the milk"), a counted item loses 1, and an item stored by weight or volume gets "How much rice did you use?" | you |
| **Undo, last turn only:** "undo that" or "that's wrong" reverts everything the last turn saved. That can be two items from one sentence, plus any place created in that turn. | you |
| Safety features such as hiding valuables are deferred to the next stage. The Echo answers only your voice. | you |
| **Asynchronous turns with Redis, a queue and one worker, as in `llm/` and `advanced-home-ai/`.** | you |
| Invocation name "home box". The real phrases are "Alexa, open home box", or a one-shot such as "Alexa, ask home box where the ghee is". | Alexa's rules |

## Approaches considered

- **A. Alexa does all the understanding.** It uses sentence patterns plus slot lists of groceries and places, and needs no model. The costs are one item per sentence, rigid phrasing, and a grocery list to maintain. It stays the fallback idea if the model path ever proves too slow.
- **B. A cloud model as the main engine.** Not the default, because of the delays seen on the ZBook's FreeLLMAPI. The chosen pipeline can still point at one for testing.
- **C. Alexa recognises the action, a model reads the details.** ← chosen.
  - Alexa only has to spot the opening words ("I bought…", "I finished…").
  - The rest of the sentence goes through the M1 Pro's FreeLLMAPI to the configured model, which by default is a 7–8B model on the M1's Ollama. The model returns structured items.
  - This allows natural sentences and short lists.

## Where things run

```
Echo Dot ─► Alexa cloud ─► Cloudflare ─► cloudflared (GL752VW, existing tunnel, one new hostname)
                                              │
                                              ▼
                         homebox-alexa  (GL752VW, Docker: api ─► Redis queue ─► worker)
                              │ api: rules + Homebox     │ worker: model calls only
                              ▼                          ▼
                         Homebox (GL752VW, Docker)   FreeLLMAPI on the M1 Pro (LAN, port 3001, Home Box AI integration only)
                                                          │  model = LLM_MODEL (default: the local Ollama model)
                                                          ▼
                                                     Ollama on the M1 Pro (native macOS, listens on the LAN)
                                                     … or any cloud engine FreeLLMAPI offers, for testing
```

New directories in this repo, each an independent subproject as the root `CLAUDE.md` requires:

- **`homebox/`**: a standalone Homebox stack, like `freellmapi/`.
  - It's reachable on the LAN, because the web UI is where places are set up and mistakes are fixed. It is never routed through a tunnel in stage 1.
  - It contains a compose file, a placeholder `.env.example` and a README runbook. `HBOX_AUTH_API_KEY_PEPPER` is required. Set `HBOX_OPTIONS_ALLOW_REGISTRATION=false` once the account exists.
  - The image is pinned to a release tag, never `:latest`. v0.27.1 is current.
- **`homebox-alexa/`**: the skill, a Python service built the same way as the other skills (FastAPI, ask-sdk, httpx, pytest; Python 3.11 in the container).
  - It's a fresh project. The Alexa security plumbing is copied once from `advanced-home-ai/`, and nothing is imported from it. That plumbing is the path token, Amazon's signature and timestamp checks, the skill-ID check and `--no-access-log`.
  - Its OpenAI-format client can reuse the streaming-free parts of `advanced-home-ai/src/advanced_home_ai/llm_client.py` as a starting point, again copied rather than imported.
  - **It uses the same asynchronous design as `llm/` and `advanced-home-ai/`:** an `api`, a Redis queue and exactly one `worker`, as three services in one compose project. `jobs.py`, `worker.py`, `deadline.py` and `progressive.py`, plus the deferral and "continue" parts of `skill.py`, are copied once from `advanced-home-ai/` and adapted. Nothing is imported. See "Asynchronous turns" below.
- **`mac-llm/`**: a runbook only, for the M1 Pro. It covers installing Ollama natively with `OLLAMA_HOST=0.0.0.0` and the model kept loaded, then registering it in the M1's FreeLLMAPI as a custom provider. It isn't tied to Home Box AI integration.

The names are deliberate: `homebox/` is the third-party app and `homebox-alexa/` is our skill.

The root `CLAUDE.md` gets layout rows for the three new directories. Its "Two Machines" section becomes four machines, with no real hostnames or addresses:
- the dev Mac;
- the ZBook: the existing skills and its FreeLLMAPI;
- the GL752VW: Homebox and Home Box AI integration;
- the M1 Pro: its own FreeLLMAPI, plus Ollama serving Home Box AI integration's model.

Real hostnames, tunnel names and IPs go only in the untracked runbook and in memory, because the repo is public.

## The conversation

Launch: "Home Box here. What did you put away, use up, or want to find?"

| Intent | Opening words (examples) | Goes to the model? |
|---|---|---|
| Add | "I bought …", "add …", "I'm putting … in …", "I kept … in …", "I'm storing …", "I got …" | yes |
| Use up / remove | "I finished …", "I used …", "remove …", "I took out …", "I gave away …", "I threw away …", "we're out of …", "… is finished" | yes |
| List a place | "what's in the …", "what do we have in the …" | no, the place is matched directly |
| Find | "where is …", "do we have …", "how much … is left" | no, the item is matched directly |
| Undo | "undo that", "that's wrong", "undo" | no |
| Continue | "continue", "go on" (and "yes" when no yes/no question is waiting) | collects a deferred model result |

Each intent captures the rest of the sentence as free text (`AMAZON.SearchQuery`). The rules in `advanced-home-ai/CLAUDE.md` apply:
- every intent-level sample needs a carrier phrase;
- a bare `{slot}` sample is allowed only as a slot sample for elicitation;
- a SearchQuery slot can't share an utterance with another slot;
- elicited slots need a dialog model with `SKILL_RESPONSE` delegation.

Build the interaction model in the console before deploying any code that elicits.

**Adding** (one by one):
```
You:   Alexa, open home box.
Alexa: Home Box here. What did you put away, use up, or want to find?
You:   I bought two packets of milk and six eggs.
Alexa: Where are you keeping the milk and eggs?
You:   The fridge.
Alexa: Saved two packets of milk and six eggs, in the refrigerator. What else did you buy?
You:   A kilo of rice in the pantry.
Alexa: Saved one kilo of rice, in the pantry. What else?
You:   That's all.
Alexa: Saved three items. Bye.
```
- After each save, Home Box AI integration asks for the next item, so plain answers work without opening words.
- "That's all", "nothing", "no" and "done" end the session with a count.
- Stop and cancel work even when heard as free text, as in `advanced-home-ai`.
- If no place was said, it asks for one. "Same place" reuses the last place.
- **Everything saved is read back**: quantity, unit and place.

**Using up / removing** follows the same rule for every kind of item. Milk that's finished and a drill that was given away both drop to 0 and keep their last place. The wording is neutral, so it works for both ("There's no drill left. It was in the attic.").
- "I finished the milk" or "I gave away the drill" sets it to 0.
- "I used two eggs" subtracts 2.
- Using more than is recorded sets it to 0 and says so.
- If the item exists in more than one place, it asks which.
- With no amount said ("used some rice"), a counted item loses 1, and an item stored by weight or volume gets "How much rice did you use?"

**Undo:** "undo that" or "that's wrong" reverts everything the last turn saved: quantities go back, items and places created in that turn are deleted, and Home Box AI integration says what it reverted. It works only within the same session, and only one step back. It's recognised both as its own intent and when heard as free text while Home Box AI integration is waiting for an answer.

**Listing:** "In the refrigerator: six eggs, two packets of milk, and butter. You've run out of paneer." Child places are included, so "kitchen" covers "kitchen › refrigerator".

**Finding:**
- "You have six eggs, in the refrigerator."
- "The drill is in the attic."
- "There's no milk left. It was in the refrigerator."
- "I don't have any ghee recorded."

## Storage rules

- **Homebox v0.26+ has one "entities" API for both items and places**: `/api/v1/entities`, with `/entities/tree` for the place hierarchy. The old `/items` and `/locations` endpoints are gone, labels are now "tags", and `locationId` is now `parentId`. Write the client against v0.27.1's OpenAPI spec.
- **Places** are created once by you in the Homebox UI, and can nest: Kitchen › Kitchen rack, Kitchen › Refrigerator, Bedroom › Almirah › Top shelf, Attic.
  - A spoken place is matched to an existing one, so "fridge" matches "Refrigerator".
  - When the match is ambiguous, for example two almirahs, it asks which one: "The bedroom almirah or the guest room almirah?"
  - For an unknown place it asks "I don't have a place called the loft. Should I add it?", and creates the place only on a yes.
- **No duplicates.** Adding an item that already exists in that place raises its quantity. The same item in a different place is a separate Homebox item. Units that don't match are converted or asked about, as decided above.
- **Quantity** is Homebox's number field. It's a float, so 0.5 works.
- **A spoken unit** ("litres", "packets", "kilo") goes in a Homebox custom text field, `Unit`, and is read back with the item. No unit means a plain count.
- **Item matching** for using up, finding and duplicates can't rely on Homebox's search, which needs every word to match and isn't fuzzy. A household inventory is small (hundreds of items at most), so the skill fetches items and places and matches them itself. Matching ignores case, articles and simple plurals, so "the eggs" matches "Egg".
- **Run-out items** stay at quantity 0, as you decided. Homebox's archive flag is not used, because archived items vanish from search.
- **Category tag** *(my call)*. The model also picks one category from a short fixed list: Groceries, Tools, Clothes, Jewellery, Household, Other. Home Box AI integration saves it as a Homebox tag, so the web UI can filter "all my tools". Speech doesn't depend on it, and a wrong category is harmless.

## Understanding sentences

- **The worker** calls the M1 Pro's FreeLLMAPI at `POST /v1/chat/completions` (OpenAI format, `stream: false`) with FreeLLMAPI's unified key. The `api` never talks to the model, as in the other two skills.
- **The model is a setting, `LLM_MODEL`.**
  - It defaults to the local Ollama model's FreeLLMAPI id, for example `custom:qwen2.5:7b`. Use the exact id FreeLLMAPI lists in `/v1/models`.
  - To test a cloud engine, change `LLM_MODEL` to any FreeLLMAPI id (a fixed cloud model, `auto:fast`, and so on) and restart. No code changes.
- **Home Box AI integration logs `X-Routed-Via` for every call**, so the logs show which engine answered each sentence while you test.
- **Requesting JSON:**
  - The reply is requested with `response_format: {"type": "json_schema", ...}` and `temperature: 0`. FreeLLMAPI passes both through.
  - Not every cloud engine honours a JSON schema, so Home Box AI integration also validates the parsed reply against its own schema. Anything that doesn't fit counts as "couldn't work that out".
  - The schema is a list of items, each with these fields:
    - `name`;
    - `quantity`: null when no amount was said;
    - `unit`;
    - `place`;
    - `category`;
    - for removals only, `all`: true for "finished", "gave away" and the like.

    Unknown text values come back as empty strings. Home Box AI integration, not the model, applies the decided rules: the defaults, unit conversion, and when to ask.
- Only add and use-up sentences are sent. Listing and finding never touch the model, so they keep working when the M1 Pro is off.
- **Place names:**
  - The model is told the household's existing place names, so it can map "fridge" to "Refrigerator" itself.
  - Keep that system prompt stable between requests, so Ollama reuses its cached prefix.
  - The skill still checks every place against Homebox, and the model is never trusted to create anything.
- The default model is `qwen2.5:7b`, kept loaded at all times with `OLLAMA_KEEP_ALIVE=-1` set in Ollama's environment. An OpenAI-format request can't ask for that, and a cold load takes longer than an Alexa turn.

## Asynchronous turns (as in `llm/` and `advanced-home-ai/`)

The model can be slow, especially a cloud engine under test. So model work never sits on Alexa's 8-second path, and **a slow answer costs an extra exchange, never a failed invocation.**

**The two sides:**
- **`api` (request side).** It verifies the request and handles every intent. For add and remove, it puts a parse job on the Redis queue and waits for the result. Once the result is in, it applies the decided rules (duplicates, units, places, the questions to ask) and writes to Homebox. Homebox calls are quick and local, so they run in the `api`.
- **`worker` (model side).** It takes a job, calls FreeLLMAPI, checks the reply against the schema, and publishes the structured items. **It never touches Homebox.** The job carries the place names the prompt needs, so all the rules live in one place: the `api`.

**How a slow add plays out:**
```
You:   I bought two packets of milk and six eggs, both in the fridge.
Alexa: (straight away, the filler) One moment.
       … the result is not ready after FIRST_WAIT_S …
Alexa: Still working on that. Say continue when you're ready.
You:   Continue.
Alexa: Saved two packets of milk and six eggs, in the refrigerator. What else did you buy?
```

**What carries over from `advanced-home-ai`, with its reasons kept:**
- The `api` waits `FIRST_WAIT_S` (5.5 s) on the first turn and `FOLLOWUP_WAIT_S` on "continue". This is a UX setting, not a correctness one.
- `progressive.py` says "One moment" straight away, from a daemon thread, swallowing any error. `PROGRESSIVE_RESPONSE=false` turns it off.
- The cross-turn state lives in session attributes as small scalars: the pending job id and kind, the parse result waiting on a question, and the undo record for the last turn. Jobs and results live in Redis with TTLs.
- **Exactly one worker.** The single Ollama model serves one request at a time anyway.
- **The worker never exits on a queue error.** It waits `QUEUE_POLL_S` and retries.
- `JOB_BUDGET_S` is a backstop against a wedged model call. Its default of 120 s matches FreeLLMAPI's own timeout for custom providers.
- **Redis** is scratch only: `--save ""`, `--appendonly no`, no volume and no published port. Nothing in it outlives its TTL, because Homebox holds all durable data.
  - Not publishing the port matters on the GL752VW, where MediaCMS runs its own Redis.
  - The client passes `socket_timeout=None` explicitly. `advanced-home-ai/CLAUDE.md` explains why: redis-py's 5 s default kills every blocking read.
- Turns that wait for "continue" don't elicit a slot. Turns that wait for the next item do.

**One deliberate difference: a new sentence never replaces a pending one** *(my call)*. In `advanced-home-ai`, a new question discards the pending one, and losing a stale answer there is harmless. Here, the pending job is something you bought, and discarding it would lose that item without telling you, which is one of the anti-goals. So if you say a new add or remove sentence while one is still pending, Home Box AI integration answers "I'm still working on your last one. Say continue first." You then repeat the new sentence. Listing, finding and undo still answer straight away, because they don't use the queue.

**Walking away mid-sentence** *(your decision, 2026-12-16)*. A session can end without Home Box AI integration ending it while a sentence is still unsaved: its parse job is pending, or a question about it is unanswered, and nobody answers the reprompt. Alexa then sends a session-ended request carrying the session state, and Home Box AI integration keeps a short note in Redis under the Alexa user id, for a day. The next "open home box" starts with "Your last one wasn't saved: *the sentence*."
- Within ten minutes (`RESULT_TTL_S`) it can be finished. A question is asked again. A pending job gets "Should I finish it?": yes or continue finishes it, with the usual read-back, and no leaves it out.
- After that, or if the model never answered, it adds "If you still want it, say it again."

Nothing is saved without being read back. This note is the one piece of cross-turn state outside the session, and like everything in Redis it is scratch.

**What stays synchronous:** listing, finding, undo, yes/no answers and the follow-up questions (place, units, "how much"). They never wait behind a model job, so they keep working when the M1 Pro or FreeLLMAPI is down.

**A test door for the pipeline** *(my call)*: `POST /parse/{token}` on the LAN, using the token only, the way `/chat/{token}` works in the other skills.
- It sends a sentence through the same queue and worker, waits up to `LAN_WAIT_S`, and returns the structured items, `X-Routed-Via` (which engine answered) and the time taken.
- **It never writes to Homebox.**
- Comparing engines is then just a `curl`: change `LLM_MODEL`, restart the worker, and send the same sentence again.

## When things fail

| Failure | What you hear |
|---|---|
| The model is still working after `FIRST_WAIT_S` | "Still working on that. Say continue when you're ready." The session stays open, and "continue" collects the result. |
| FreeLLMAPI or the model is unreachable or rejects the request, the reply fails the schema, or the job exceeds `JOB_BUDGET_S` | "I couldn't work that out just now. Try again in a moment." The worker logs the status and FreeLLMAPI's `X-Fallback-Trail`. Listing and finding still work. |
| "Continue" when nothing is pending | "There's nothing waiting. What did you put away, use up, or want to find?" |
| A session ended unanswered with a sentence unsaved | On the next launch: "Home Box here. Your last one wasn't saved: …", then "Should I finish it?" or the question again; once too old to finish, "If you still want it, say it again." |
| Homebox is unreachable | "I can't reach the inventory right now." |
| The item isn't found when using up | "I don't have any ghee recorded." |
| The match is ambiguous (two places, two similar items) | A short which-one question. |

## Security and privacy

- **The Alexa endpoint** has the same two gates as the existing skills: a secret path token, then Amazon's signature and timestamp check. It also checks the skill ID and runs with `--no-access-log`. It's reachable only through the GL752VW's tunnel, on a new hostname.
- **Homebox** is LAN-only, with registration turned off after the household account is created.
  - The skill authenticates with a Homebox API key, an `hb_…` Bearer token kept only in `homebox-alexa/.env`.
  - Keys expire after 30 days by default, so create it with an explicit far-future `expiresAt` and note renewal in the runbook.
- **FreeLLMAPI on the M1 Pro** is reachable on the LAN at a fixed address, behind its unified key, which goes in `homebox-alexa/.env`. It's never exposed through a tunnel.
- **Ollama on the M1 Pro** listens on the LAN (`OLLAMA_HOST=0.0.0.0`) with no authentication. That is your accepted choice for a stack you control.
  - `FREEAPI_BLOCK_PRIVATE_PROVIDER_URLS` must stay off, or FreeLLMAPI refuses the LAN endpoint.
- **When `LLM_MODEL` is a cloud engine,** or FreeLLMAPI falls back to one, the sentences go to that provider. This is accepted.
- Every `.env` is gitignored, and `.env.example` files hold placeholders only.

## Operations

- **The M1 Pro as a server:**
  - Ollama is installed natively, because Docker on macOS can't use the Apple GPU.
  - It never sleeps while on power.
  - It starts Ollama at login.
  - It has a fixed IP from the router.
  - The runbook covers what happens after a power cut or reboot. If FileVault is on, nothing runs until someone logs in.
- **The GL752VW:**
  - Pick free ports after checking `ss -ltn`. openHAB normally holds 8080 and 8443, and MediaCMS holds 80. Homebox defaults to 3100, and the skill is around 8082.
  - Give it a fixed IP and a wired connection if possible.
  - Make sure closing the lid doesn't suspend it.
- **Backups:** Homebox is the first data in this setup that can't be rebuilt. Copy its data volume to the USB disk on the GL752VW every night, and document and test a restore.

## Verification

1. **Pipeline smoke test.** This is not a timing gate; timing is measured later. From the GL752VW, send one extraction to `http://<m1>:3001/v1/chat/completions` with the configured `LLM_MODEL`, `response_format` json_schema and a two-item sentence. Check that:
   - it returns valid JSON;
   - `X-Routed-Via` names the local Ollama endpoint.

   Repeat once with a cloud model id, to prove that switching is only a configuration change.
2. **Unit tests**, with no network. Homebox and FreeLLMAPI are faked with respx, Redis with fakeredis (as in `advanced-home-ai/tests/conftest.py`), and Alexa envelopes are built like `advanced-home-ai/tests/test_skill.py`. Cover:
   - **the asynchronous path:**
     - a result inside `FIRST_WAIT_S` is spoken on the same turn;
     - a late result defers with "say continue", and "continue" collects it;
     - "continue" with nothing pending;
     - a new add while one is pending is refused, not superseded, and the pending item is not lost;
     - listing, finding and undo answer while a job is pending;
     - the deferral turn doesn't elicit;
   - **the worker:**
     - it never exits on a queue error;
     - `JOB_BUDGET_S` backstops a wedged call;
     - it publishes "failed" on 401, 429, unreachable and off-schema replies;
     - it never calls Homebox;
   - **`JobStore`** passes `socket_timeout=None`;
   - **`/parse/{token}`:** token-gated, returns items, the engine and the timing, and makes no Homebox calls;
   - each story;
   - duplicates raising the quantity;
   - the unknown-place yes/no;
   - using up past zero;
   - an ambiguous place;
   - "same place" and "that's all";
   - stop and cancel heard as free text;
   - the model timing out, or returning bad or off-schema JSON;
   - listing and finding with the model down;
   - read-back content;
   - `LLM_MODEL`, `FIRST_WAIT_S`, `FOLLOWUP_WAIT_S` and `JOB_BUDGET_S` are read from the environment;
   - a durable item (clothes, a tool) added and removed with the same rules as groceries;
   - a nested place, and an ambiguous one (two almirahs);
   - the category tag;
   - unit conversion (grams ↔ kilos, ml ↔ litres), assuming the stored unit when none is said, and the clash question;
   - removing with no amount (a counted item loses 1; weight or volume asks how much) and with `all`;
   - undo after a single add, a two-item add, a removal and a created place, plus undo heard as free text.
3. **An interaction-model test**, like `test_interaction_model.py`. It checks that carrier phrases are present, that every elicited slot has slot samples, and that the dialog model covers them.
4. **On the devices:**
   - the four stories on the Echo Dot, once with groceries and once with non-groceries (clothes in an almirah, a tool in the attic);
   - adding a two-item list;
   - "same place";
   - an unknown place;
   - using something up to zero, then finding it ("you're out");
   - listing a place that has run-out items;
   - turning off the M1 Pro and confirming listing and finding still work;
   - one add while MediaCMS is transcoding;
   - one session with `LLM_MODEL` switched to a cloud engine, including a deferred answer collected with "continue";
   - from the GL752VW, `curl /parse/{token}` with the same sentence against the local model and a cloud engine;
   - "undo that" right after a two-item add;
   - "used some rice" for rice stored in kilos.

## Left to the builder

- The exact sample utterances.
- The dialog-model shape, such as how the place answer and the yes/no are captured while eliciting.
- Speech wording beyond the examples.
- Matching thresholds and plural handling.
- How long place listings are trimmed for speech.
- The prompt text.
- The default values for the TTLs, `QUEUE_POLL_S` and `LAN_WAIT_S`, starting from `advanced-home-ai`'s.
- How "yes" is read when a yes/no question and a pending job could both claim it. The question waiting for an answer wins, then the pending job.
- Ports, after the `ss -ltn` check.
- The backup schedule and tool.
- Skill icons, which must differ from the other two skills'.
- Locales: build for the Echo Dot's locale (`llm/` uses en-US and en-IN).
