# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Ignore `.idea/` and its contents entirely.

## What This Is

**Home Box AI integration**, an Alexa skill invoked as **"home box"**: a voice-run household inventory. You tell it what you put away and what you used up, and ask what's in a place or where something is. The records live in Homebox (`../homebox/`), a self-hosted inventory app, so they can also be browsed and fixed in its web UI. The design is `../docs/superpowers/specs/2026-12-12-home-box-design.md`, amended by `../docs/superpowers/specs/2026-12-18-home-box-free-wording-design.md` (free wording), which wins where they disagree.

Alexa does speech-to-text and text-to-speech. **A language model reads everything said, except a few control words**, with what was just asked, and turns it into a *reading*: the answer to a waiting question, a place per item, and the requests made (add, use, set, list, find, undo, done, help, other). It's reached through the M1 Pro's FreeLLMAPI. That's the local Ollama model by default, but any FreeLLMAPI engine can be chosen, including cloud ones, and FreeLLMAPI may fall back to one. The control words (stop, continue, yes, no, undo, that's all, help) never touch the model; listing and finding now do.

It shares nothing with `../llm/` or `../advanced-home-ai/`. A few files were **copied** from advanced-home-ai once and are owned here now: `deadline.py`, `progressive.py`, and parts of `jobs.py`, `worker.py`, `llm_client.py`, `skill.py` and `main.py`. Never import across projects.

## Four Machines

- **The dev Mac**: this checkout. Local venvs use `python3.14`; the containers run 3.11; `requires-python` is `>=3.10`.
- **The GL752VW** (Ubuntu): runs this stack and Homebox, next to openHAB, MediaCMS and that machine's own cloudflared tunnel.
- **The M1 Pro** (macOS): runs Ollama natively and its own FreeLLMAPI, used only by Home Box AI integration. See `../mac-llm/README.md`.
- **The ZBook**: the other two skills and their FreeLLMAPI. Home Box AI integration never uses anything there.

Real hostnames, IPs and tunnel names stay out of this repo. It's public.

## Commands

```bash
python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # setup
.venv/bin/python -m pytest -q                                    # all tests
.venv/bin/python -m pytest tests/test_skill.py -q                # one file
.venv/bin/python -m ruff check --fix src tests                   # lint

docker compose up -d --build      # full stack (needs .env; see deploy/DEPLOY.md)
docker compose logs -f worker     # which engine read each sentence
```

The tests are hermetic:

- `tests/fakes.py` has an in-memory Homebox, and `household()` builds the standard household every engine and skill test starts from;
- `fakeredis` stands in for Redis and `respx` for HTTP;
- `tests/envelopes.py` dispatches real Alexa envelopes through ask-sdk.

`docker compose config` fails without a `.env`. That's deliberate: starting without `SKILL_ID` would leave the skill open.

## Where the Code Lives

Two processes run the same package from opposite ends of Redis. Most modules belong to exactly one of them.

**Request side (`api`).** It's bound by Alexa's ~8 s limit, never talks to the model, and is the only thing that talks to Homebox.

- `main.py`: the routes and the two gates.
- `skill.py`: the intent handlers and the cross-turn state machine. It acts on each reading: answers the waiting question, then runs the requests in order.
- `openers.py`: the control words, matched exactly against the whole utterance (`openers.control`). Everything else goes to the model.
- `engine.py`: **all the inventory rules**: defaults, unit conversion, duplicates, which question to ask, what to write, find, list and undo.
- `matching.py`: item and place matching.
- `homebox.py`: the Homebox client.
- The pure helpers `units.py`, `amounts.py`, `speech.py` and `records.py`.
- `progressive.py`: the "One moment" filler.

**Worker side.** It has no time pressure and **never calls Homebox**.

- `worker.py`: the drain loop.
- `parsing.py`: the reading: the prompt, the JSON schema (`answer`, `places`, `requests`) and reply validation.
- `llm_client.py`: one non-streaming FreeLLMAPI call.
- `deadline.py`: the `JOB_BUDGET_S` backstop.

**Shared:** `jobs.py` is the Redis boundary, and `config.py` holds the single cached `Settings`.

**Neither:** `wording.py` is the wording check, a command run by hand inside the api container. It sends `deploy/wording.txt`'s sample sentences through `/parse` and compares the intents the model read. Run it after any model or prompt change (`deploy/DEPLOY.md`).

The job carries the sentence, what was just asked, and the household's place and item names, so the prompt can map "fridge" to "Refrigerator" and "dahi" to "Curd" without the worker touching Homebox. That keeps every rule in one place, the api.

## The Inventory Rules (`engine.py`)

- **A request is resolved completely before anything is written.** Every place is matched or asked about, every duplicate found, and every unit clash settled. Only then are its items saved, together, and read back. So a request abandoned halfway through its questions saves nothing. A sentence can hold several requests ("I finished the milk and bought two new packets"); they run in order, and one undo record covers the whole sentence. Keep this property; it's what makes undo and "your last one wasn't saved" honest.
- **No duplicates.** Adding an item that already exists in that place raises its quantity. The same name in a different place is a separate item.
- **Units** are canonicalised ("kilo" → `kg`; "count", like "pieces", is a plain count). Grams ↔ kilos and ml ↔ litres convert. No unit said means the stored unit. Anything else is a clash, and the user is asked "How many packets is a litre?".
- **Removing.** `all` sets the quantity to 0. A stated amount subtracts, never below 0, and the read-back says so, **even when the model also set `all`**: "used up 128 eggs" out of 167 leaves 39 (it once emptied them). No amount: a counted item loses 1, and a weighed or measured item gets "How much … did you use?".
- **Setting a count** (`Engine.set_count`, the `set` request): "I have 39 eggs now" or "update the eggs count to 39" makes the quantity what was said, whatever was recorded. Before it existed, each such sentence was saved as an add. The item is found as for removing (narrowed by the place said, which-one when several match), and units follow the adding rules (none said means the stored one; a real clash is asked). With no number it asks "How many eggs do you have now?", reusing the how-much question, so a worded answer works without the model. The write is a `PATCH`, the old quantity goes in the undo record, and the read-back is an add's ("You now have 39 eggs, in the refrigerator."). Only a set keeps a quantity of 0 from the model (`parsing.Request`); in any other request 0 means no amount. If none of a set's items is recorded and each has a count above zero, it's an add instead, which may ask where. In `skill.py`, `WRITES` and `WRITE_KINDS` are the requests and question kinds that write: they share the undo record, wait behind a question, and leave the walk-away note.
- **Run-out items stay at quantity 0.** Homebox's archive flag is never used, because archived items vanish from search. Finding them says "There's no milk left. It was in the refrigerator."
- **Places are never created without a yes.** An unknown place gets "Should I add it?". A shared name ("Almirah" under both bedrooms) gets a which-one question.
- **Matching is done here, not by Homebox's search**, which needs every word to match and isn't fuzzy. The household is small, so the api fetches items and places and matches them itself, ignoring case, articles and simple plurals.
- **A place matches however its name is written** in the web UI (`matching.match_places`). Camel case is split ("StoreRoom" is "store room"), and spaces don't matter either way ("storeroom", "bath room"), because Alexa's transcript and the name a person typed often disagree. A name said only as part of a longer name that was said is the longer one ("open almirah" is the OpenAlmirah, not an almirah). Places are spoken as words ("the store room almirah"), and which-one answers match the same way (`engine.choose`).
- **Numbers are written as digits in speech** ("Saved 2 packets of milk"); Alexa reads them as words. `speech.number` rounds float noise away.

## What Runs Where

This compose project (`homebox-alexa`) owns exactly three services: `api`, `worker` and `redis`. It has no `container_name:` and no named network.

Three dependencies are **deliberately not in compose**:

- **Homebox** is its own stack in `../homebox/`, because it holds the only durable data. The api reaches it through the host's published port, as `http://host.docker.internal:3100` (`extra_hosts: host-gateway`). With ufw active, this project's subnet must be allowed to reach port 3100 (`deploy/DEPLOY.md` step 5).
- **FreeLLMAPI and Ollama** run on the M1 Pro. The worker reaches them over the LAN at `LLM_URL`.
- **cloudflared** is the GL752VW's existing tunnel container. `deploy/cloudflared-ingress.yml` is a fragment to merge into it, exposing only `/alexa/<token>`.

`api` publishes host port **8082**, because openHAB holds 8080. It's 8080 inside the container. It's published on `0.0.0.0` on purpose: cloudflared reaches it through the host, and `/parse/<token>` is for the LAN.

## The Asynchronous Turn

Alexa fails an invocation if the endpoint doesn't answer within about **8 seconds**, and a model, especially a cloud one under test, can be slower than that. So **model work is never on the request path**:

1. Unless the sentence is a control word, the `api` pushes `{sentence, asked, places, items}` onto a Redis list and waits up to `FIRST_WAIT_S` (5.5 s) for the result. Only if nothing has arrived after `PROGRESSIVE_AFTER_S` (1.5 s) does it say "One moment", so a fast model answers without it.
2. The `worker` pops the job, calls FreeLLMAPI with a strict JSON schema, validates the reply against its own schema, and publishes the reading.
3. If the result lands inside the wait, the api acts on it: it applies the rules, writes to Homebox and reads back on the same turn. If not, it says *"Still working on that. Say continue when you're ready."* and keeps the session open. "Continue" then collects the result, waiting `FOLLOWUP_WAIT_S`.

**A slow answer costs an extra exchange, never a failed invocation.** `FIRST_WAIT_S` is a UX knob, not a correctness one.

Things worth preserving:

- **A new sentence never supersedes a pending one.** advanced-home-ai discards a pending question when a new one arrives, and losing a stale answer is harmless there. Here the pending job may be something you bought, and discarding it would lose the item without telling you, which is an anti-goal. So any sentence while one is pending, a find or a listing included, gets *"I'm still working on your last one. Say continue first."* (`BUSY`). Only the control words answer straight away.
- **Only control words skip the model**: stop, cancel, exit, bye, never mind; continue, go on, carry on; yes and no; undo, undo that, that's wrong; that's all, done, nothing else; help. They're matched against the whole utterance, so "undo the milk" goes to the model. An undo the model reads counts only if what was said has a word for one (undo, forget, wrong, scratch, cancel, mistake, galat, "take it back", … in `skill._asks_undo`): qwen2.5:7b read "I put the empty suitcase in the attic" as an undo plus an add, which would have taken back the sentence before.
- **A question waiting for its answer is answered first.** The model is told what was asked, so "in the fridge I think" is an answer to "Where…?". A new add or use while a question waits gets *"Let's finish this first."*; every find or listing in the sentence is answered, and the question asked again. Requests after the one that raised a question wait in `queued` and run once it's answered. An item restated in the answer ("put the two butter in the fridge") is the answer, not a new add. Whatever else an answer asks for is never dropped: after a "no" it runs straight away, after a "yes" it waits behind the question. A pending job while a question waits is always its answer, so "yes", "no" or "continue" collects it first.
- **An answer with no question waiting is ignored.** A place given for an item no request names is that item put away, or used after "What else did you use up?" (`skill.planned_requests`): the model may read "I kept the jam in the pantry, and where are the eggs" as a place for the jam plus a find, and the jam must not be lost unsaid. Only an item actually said counts (`matching.said_in`): qwen2.5:7b once read "what all is there in the store room" as a listing plus a place for milk, and once as the place for milk alone. A reading of nothing but places for items never said, all one place, is a listing of that place (`skill._invented_listing`); a listing writes nothing, so a wrong guess costs only what is spoken. The same holds in an answer to "Where…?": a place for an item the question isn't about ("in the fridge, and I also got bread for the rack") is that item put away; in answers to other questions a stray place is ignored. Back-to-back adds that name no place are one add, so one "Where…?" covers "two packets of milk and six eggs". When the model leaves an add without a place and gives none to anything else in the sentence, the sentence itself is looked at (`skill.with_place_said`, `matching.sentence_place`). If it names one place apart from the items and what is found or listed, the add goes there: qwen2.5:7b dropped "the kitchen attic" from "stored the old mixer in the kitchen attic". A name several places share ("the almirah") goes to the which-one question. Two places, or none, still get "Where…?", and so does "I bought a new box", because an item's own name is no place. An add or use whose `target` isn't one of its own items has its place there (`skill._target_as_place`): qwen2.5:7b read "I kept my saree in the storeroom almirah" with the saree's place empty and the target "storeroom almirah". A reading with nothing to do is *"Sorry, I didn't catch that."*
- **Stopping never hides unsaved work.** "Stop", "that's all" or "no" while a job, a question or queued requests are pending ends with *"Your last one wasn't saved."* Stop, undo and "no" all drop the queued requests.
- **Homebox failing partway through a sentence** keeps what earlier requests saved, read back and in the undo record, and says *"The rest wasn't saved."*
- **Walking away is told next time.** When Alexa ends the session itself (nobody answered the reprompt) with a job or an add or use-up question pending, `SessionEndedHandler` leaves a note in Redis. The note is per Alexa user and lasts `UNSAVED_TTL_S`, a day (`JobStore.remember_unsaved`). The next launch takes it and says *"Your last one wasn't saved: …"*: the sentence, or, when part of it was already saved, the items still unsaved ("jam").
  - **Within `RESULT_TTL_S`**, the launch asks the question again, with its queued requests, or offers the job with *"Should I finish it?"*. The job is offered only if its result is waiting, or the session ended less than `JOB_BUDGET_S` ago.
  - **Afterwards**, it says *"If you still want it, say it again."*
  - **"No" to that offer drops the job.** It's the only time a pending job is dropped, and it's flagged by `resumed`.
  - **One-shot invocations don't read the note.** This note is the only cross-turn state kept outside the session attributes.
- **Exactly one worker.** The M1's single Ollama model serves one request at a time anyway.
- **The worker never exits on a queue error or on configuration it can't fix.** A missing `LLM_URL` or `LLM_API_KEY` is logged at ERROR at startup. `JOB_BUDGET_S` (120 s, matching FreeLLMAPI's custom-provider timeout) is only a backstop against a wedged call.
- **Every failure publishes a result**, `{"ok": false, "reason": …}`, so no turn ever hangs. Unreachable, timeout, HTTP errors and an off-schema reply all become *"I couldn't work that out just now."*, and the worker logs the reason with FreeLLMAPI's `X-Fallback-Trail`.
- Every parsed sentence logs the engine that read it, from `X-Routed-Via`.

## Redis Is Not Published

MediaCMS runs its own Redis on the GL752VW, so this project's Redis publishes no port. That avoids a bind conflict on 6379, and, worse, a service silently reading jobs from somebody else's Redis. It's scratch only (`--save "" --appendonly no`, no volume). Homebox holds everything durable.

**The client must have no socket timeout.** Every read is a blocking one (`BRPOP` in `take`, `BLPOP` in `collect`, up to `LAN_WAIT_S` on `/parse`). redis-py 8 defaults the socket timeout to 5 s, and with `QUEUE_POLL_S` also 5 s the worker's `BRPOP` loses that race on every poll: a healthy Redis then looks permanently unreachable. `JobStore` passes `socket_timeout=None` explicitly, plus `socket_connect_timeout=5` and `socket_keepalive=True` so a dead peer is still noticed. Don't drop it.

## State Lives in Session Attributes, Small

The cross-turn state machine is these keys (`skill.py`):

| Key | Meaning |
|---|---|
| `pending_job` | A job still on the queue: a sentence the model hasn't read yet. |
| `question` | A follow-up question waiting for its answer, serialised with the request's items so far. |
| `asked` | What the last listening turn asked (its reprompt), sent to the model with the next sentence. |
| `queued` | The requests of a sentence waiting behind the question one of them raised. |
| `last_place` | The last place saved to, for "same place". |
| `saved_count` | For the goodbye: "Saved 3 items. Bye." |
| `undo` | What the last sentence wrote: quantities to restore, items and places to delete. |
| `started` | The sentence being worked on has started its own `undo` record, so its answers and queued requests add to it. A sentence that has only listed so far hasn't. |
| `said` | The words of the sentence being worked on, for the note left if the session ends before it's saved. |
| `resumed` | The pending job came back from an earlier session, so "no" leaves it out instead of ending the session. |
| `reply` | The words of a reply to a waiting question while the model reads them, for the engine to try if the model reads no answer. |

A new sentence starts a new `undo` record at its first add or use, and every later request and each answer to its questions adds to it. Jobs and results live in Redis with TTLs. A three-item question with three requests queued behind it stays well under 4 KB (`test_session_attributes_stay_small_with_queued_requests`).

**If Homebox fails during a turn, the session attributes are restored** to what they were, so the same answer works once it's back. A reading that was already collected can't be put back on the queue, so the state is restored to just after it was collected: a waiting question stays (and the answer can be said again), and otherwise an add or use says *"I can't reach the inventory right now. Your last one wasn't saved."* Once part of the sentence is written, nothing is restored, so it can't be saved twice.

**Homebox failing partway through saving a sentence** is handled the same way. The engine takes back what that sentence had already written, newest first (`Engine._rollback`), so nothing was saved and the turn can be retried; a place created by "yes" is taken back too. If the take-back fails as well, which is likely when Homebox has gone away, the engine raises `PartlySaved` with what is still written. The skill makes that the undo record, drops any question, and says *"…only part of that was saved. Once it's back, say undo that, then say it again."* Undo is safe to retry: quantity writes set a value, and deleting something already gone (404) counts as done.

## Homebox (v0.27.1)

Since v0.26 Homebox has **one "entities" API** for items and places (`/api/v1/entities`, plus `/entities/tree` for the place hierarchy). Labels are now "tags", and an item's place is its `parentId`. `homebox.py` is written against v0.27.1's swagger:

- `POST /entities` can't set custom fields, so an item's unit (the custom text field `Unit`) is written by a follow-up `PUT`. If that `PUT` fails, the new item is deleted again.
- **`PUT` replaces the whole entity and clears every field it omits.** It's only ever sent for an item just created. **Every quantity change uses `PATCH {id, quantity}`**, which touches nothing else, so notes or prices added in the web UI survive.
- The category (Groceries, Tools, Clothes, Jewellery, Household, Other) is a tag, created on first use. Speech never depends on it, and tags are never read for anything else. The tag list is read afresh for every new item, never remembered: Homebox refuses an item carrying a tag that was deleted in the web UI, so a remembered id would fail every new item in that category until the api restarted.
- API keys (`hb_…`) expire after **30 days** unless created with an explicit `expiresAt`.
- Every failure (unreachable, timeout, any HTTP error) is raised as `HomeboxUnavailable` and spoken as *"I can't reach the inventory right now."*

The image is pinned to a release tag in `../homebox/compose.yaml`, never `:latest`, because this client depends on the API's exact shape. Re-check the swagger before upgrading.

## The Model

`LLM_URL` points at the M1's FreeLLMAPI (`http://<m1-lan-address>:3001/v1`), and `LLM_API_KEY` is its unified key. **`LLM_MODEL` is the switch.** It defaults to `custom:qwen2.5:7b`, the local Ollama model as FreeLLMAPI lists it, and any id from `GET /v1/models` works. Changing it is `.env` plus `docker compose up -d`, never a code change.

The request is plain OpenAI chat completions with `response_format: json_schema` (strict), `temperature: 0` and `stream: false`. Not every engine honours the schema, so `parsing.py` validates the reply itself and strips a code fence first. An item with an empty name is dropped rather than failing the reading (qwen2.5:7b sometimes pads a request with one). After one of the four open questions (`skill.OPEN_QUESTIONS`: "What did you put away…?", "What else did you buy?", "What else did you use up?", "Anything else?") an answer is ignored, and the wording check scores it the same way. Naming them in the prompt, with an example per kind of follow-up answer, was tried on qwen2.5:7b and made it worse (43/54 to 36/54: it stopped returning requests for plain listings, finds and adds), so the prompt was put back. Any prompt change goes through the wording check before it stays.

The system prompt stays byte-identical between requests, apart from the sorted place and item lists at its end, so Ollama reuses its cached prefix; what was asked and what was said go in the user message. The model is told the household's place and item names, so "fridge" reads as "Refrigerator" and "dahi" as "Curd", but every place and item is still checked against Homebox, and the model is never trusted to create anything. Places are told as words ("StoreRoom" as "Store Room"), and a shared name also with the parents that tell it apart, "Store Room Almirah" beside "Almirah" (`matching.place_names_for_model`): with the bare names alone, "storeroom almirah" could come back as just "Almirah" or just "Store Room", which is the wrong level. The wording check's `@` cases measure where places end up. After any model or prompt change, run the wording check (`wording.py`). Ollama must keep the model loaded (`OLLAMA_KEEP_ALIVE=-1` on the M1), because a cold load takes longer than a turn.

## Security Posture

- The ingress rule exposes only `/alexa/<token>`. **`/parse/<token>` is gated by the token alone** (a LAN caller can't produce an Amazon signature), so it must never be routed through the tunnel. Neither must Homebox (3100) or the M1's FreeLLMAPI (3001).
- Every Alexa request passes two gates, **cheapest first**. First the `ENDPOINT_TOKEN` path secret, compared with `secrets.compare_digest`, where a rejection is a **404** rather than a 401. Then Amazon's signature and timestamp verification (`WebserviceSkillHandler`) plus `SKILL_ID`. `VERIFY_REQUESTS=false` is for offline tests only. `tests/test_endpoint.py` pins all of this.
- uvicorn runs with **`--no-access-log`**, because the access log would write the token to disk on every request. Rotate the token with `docker compose up -d`, **not `restart`**, which keeps the old environment.
- `LLM_API_KEY`, `HOMEBOX_API_KEY` and `ENDPOINT_TOKEN` live only in the GL752VW's `.env`, which is gitignored.
- When `LLM_MODEL` names a cloud engine, or FreeLLMAPI falls back to one, everything said to Home Box but the control words, and the household's place and item names, go to that provider. That's accepted, and the skill manifest says so.

## Alexa Interaction Model

`alexa/interaction-model.json` must be pasted into the developer console. No code here deploys it. Its invocation name is **`home box`**.

- **Every turn that waits for the user's next sentence elicits `AnswerIntent.text`** (`skill._listen`), so the reply is taken whole, however it's worded, and goes to the model with what was asked (`asked`). A bare `{text}` is allowed only as a **slot sample**. Every intent-level sample of a SearchQuery slot needs a carrier phrase, and a SearchQuery slot can't share an utterance with another slot.
- **The samples are frozen.** They serve only the one-shots ("Alexa, ask home box where the ghee is") and no longer have to match any code: inside a session every sentence arrives whole through the elicitation. A one-shot's sentence is rebuilt from a fixed opening and its slot (`skill.OPENINGS`: "I put away …", "I used …", "I finished …", "what's in …", "where is …") and goes to the model like any other. `test_interaction_model.py` checks the model's shape, not its wording.
- Turns waiting for "continue" (`STILL_WORKING`, `BUSY`) do **not** elicit. Eliciting there would make "continue" a new sentence.
- **While a question is pending, the model decides what's its answer.** "I put them in the fridge" answers "Where are you keeping…?", whichever intent Alexa matched. The control words are honoured as themselves, and "no" (said, or read by the model as the answer) drops the question, except for "Should I add it?". If the model reads no answer and nothing else in the reply (at most the question's own item, restated), the words themselves are tried by the engine's rules, as stage 1 read every answer: "same place", yes or no (to "Should I add it?", a reply that starts with one, such as "no, don't add it"; control words stay exact), a number for a unit clash, an amount for "How much…?" (`engine.answers_in_words`); a pick from a which-one question's options, "the guest room one" (`Engine.picks`); and, for "Where…?", a place the household already has, named in the words (`matching.sentence_place`). Any other words are never taken as a place, so a new place is only ever offered for an answer the model read. A place the model gives under a name the question isn't waiting on ("fan" for "old fan") is no answer either: qwen2.5:7b did that to "the attic" after "Where should the old fan go, then?", and the question came back every time. None of this applies when the reply asks for anything else: in "I also bought milk for the fridge" the fridge is the milk's.
- `ElicitSlot` is legal only because the model declares a **dialog model** for `AnswerIntent`, with `delegationStrategy: SKILL_RESPONSE`.

**Build order matters:** paste the model and **Build Model** for every locale *before* Alexa can reach code that elicits. Otherwise Alexa rejects every response carrying the directive. A new intent ships by two routes: the handler with `docker compose up -d --build`, and the model only through the console.
