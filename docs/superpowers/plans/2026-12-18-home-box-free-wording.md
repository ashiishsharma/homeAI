# Home Box AI integration: free wording, implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every sentence the user says, except a few exact control words, is read by the model. The model returns one structured "reading": an answer to the question Home Box AI integration asked, and/or a list of requests. The skill routes that reading through the unchanged inventory engine.

**Architecture:**
- The worker sends each job to the model with a reading schema. The job carries the sentence, what the skill last asked, the place names and the item names.
- The skill (`skill.py`) no longer sorts sentences by opening words. It handles a few exact control words itself and submits everything else as a job.
- When the reading arrives, the skill either answers the waiting question (`Engine.answer` or the new `Engine.answer_places`) or runs the requests in order through `Engine.add`, `Engine.remove`, `Engine.list_place` and `Engine.find`.
- Requests left over after a question wait in the session.

**Tech Stack:** Python 3.11 (container) / 3.14 (dev venv), FastAPI, ask-sdk, pydantic v2, redis-py, httpx, pytest + fakeredis + respx, ruff.

**Spec:** `docs/superpowers/specs/2026-12-18-home-box-free-wording-design.md` (approved 2026-12-18). It amends `docs/superpowers/specs/2026-12-12-home-box-design.md`.

## Global Constraints

- **Where things run.** All code is in `homebox-alexa/`. Commands run from there: `.venv/bin/python -m pytest -q` and `.venv/bin/python -m ruff check src tests`. Branch `home-box`.
- **Repo rules.**
  - Never add a `Co-Authored-By` trailer to commits.
  - The repo is public: no real hostnames, tokens or skill IDs in tracked files.
  - Check `git config user.email` is non-empty before committing.
  - Don't push; the user pushes.
- **Naming.** In docs and comments, our system is the "Home Box AI integration" and the inventory app is "Homebox". Spoken lines keep "Home Box here …".
- **The interaction model** (`alexa/interaction-model.json`) **does not change** (spec: one-shots kept as they are).
- **The engine is unchanged in what it decides.** The only engine addition is `answer_places`.
- **Control words, matched exactly against the whole utterance** (spec):
  - stop, cancel, exit, bye, never mind;
  - continue, go on, carry on;
  - yes and no (`engine.is_yes` / `engine.is_no` sets, plus `AMAZON.YesIntent` / `AMAZON.NoIntent`);
  - undo, undo that, that's wrong;
  - that's all, done, nothing else;
  - help.

  Reuse the sets already in `openers.py` (`_STOP`, `_UNDO`, `_CONTINUE`, `_DONE`, `_HELP`).
- **Request intents** (spec): `add`, `use`, `list`, `find`, `undo`, `done`, `help`, `other`.
- **Kept from stage 1:**
  - `FIRST_WAIT_S`, `FOLLOWUP_WAIT_S` and `JOB_BUDGET_S`;
  - "say continue";
  - BUSY (never supersede a pending job);
  - read-back of every save;
  - places created only on a yes;
  - session attributes under 4 KB.
- **"One moment" timing.** It is sent only when no reading has arrived after `PROGRESSIVE_AFTER_S`, a new setting defaulting to `1.5`.
- **What leaves the house.** Item names and every sentence may go to a cloud provider. This is accepted, with no guard (spec). The manifest description is corrected.

## Review Focus

1. **A reading with an `answer` when no question is waiting** (the model hallucinates one). The answer is ignored and the requests run. With no requests, the user hears "Sorry, I didn't catch that …". The test is in Task 3.
2. **Malformed requests:**
   - an add or use with no items;
   - a list or find with an empty target;
   - an unknown intent string.

   None of these may crash a turn. An itemless add or use says it caught no items, an empty target is "didn't catch that", and an unknown intent becomes `other`. Tests are in Task 1 (validator) and Task 3 (skill).
3. **Homebox failing on the second request of a sentence, after the first was saved.** The first stays saved, in the undo record, and read back. The user hears that the rest wasn't saved. The test is in Task 4.
4. **Stop, undo or "no" while requests are queued behind a question.** The queued requests are dropped. Stop says "Your last one wasn't saved.", and undo takes back what the sentence saved. The tests are in Task 4.
5. **Session size with queued requests.** A three-request sentence with a waiting question stays under 4 KB. The test is in Task 4.

---

### Task 1: The reading: schema, prompt, job and worker

**Files:**
- Modify:
  - `src/homebox_alexa/parsing.py` (replace the items-only schema and prompt with the reading);
  - `src/homebox_alexa/jobs.py` (the `Job` shape and `submit`);
  - `src/homebox_alexa/worker.py` (call `read_sentence`).
- Test: `tests/test_parsing.py` (rewrite), `tests/test_jobs.py`, `tests/test_worker.py`.

**Interfaces:**
- Produces, in `parsing.py`:
  - `INTENTS = ("add", "use", "list", "find", "undo", "done", "help", "other")`.
  - `ParsedItem` (unchanged).
  - `PlacedItem(BaseModel)`: `item: str`, `place: str`.
  - `Request(BaseModel)`: `intent: str` (an unknown value becomes `"other"`, case-insensitive match otherwise), `items: list[ParsedItem] = []`, `target: str = ""`.
  - `Reading(BaseModel)`: `answer: str = ""`, `places: list[PlacedItem] = []`, `requests: list[Request] = []`.
  - `RESPONSE_FORMAT`: a strict `json_schema` named `"home_box_reading"`. Its object requires `answer`, `places` and `requests`, with `additionalProperties: false` at every level. Each request requires `intent` (enum `INTENTS`), `items` (the existing item schema) and `target`.
  - `build_messages(sentence: str, asked: str, places: list[str], items: list[str]) -> list[dict]`. It returns a system message, then a user message.
    - The system message is the instructions, then `"The household's places are: "` + the `; `-joined sorted places + `"."`, then `"\nThe household's items are: "` + the `; `-joined sorted unique items + `"."`. An empty list is written as `(none yet)`.
    - The user message is `f'The assistant asked: "{asked}"\nThey said: "{sentence}"'`.
  - `read_reply(text: str) -> Reading | None`. It strips a code fence as today and returns None on any JSON or validation error.
  - `read_sentence(client: LLMClient, sentence: str, asked: str, places: list[str], items: list[str], deadline: Deadline) -> dict`. It returns the keys `ok`, `reading` (a `Reading.model_dump()`, or `{}` on failure), `routed_via`, `reason`, `fallback_trail` and `model_seconds`. An off-schema reply gives `reason="off-schema"`.
  - Remove `parse_sentence` and `_KIND_LABELS`.
- Produces, in `jobs.py`:
  - `Job(id: str, sentence: str, asked: str = "", places: list[str] = [], items: list[str] = [])`, with no `kind`. `from_json` tolerates missing `asked` and `items`, and ignores an old `kind`.
  - `JobStore.submit(sentence: str, asked: str, places: list[str], items: list[str]) -> str`.
- Produces, in `worker.py`: each job is read with `read_sentence(client, job.sentence, job.asked, job.places, job.items, Deadline(settings.job_budget_s))`. The success log line reads `"job %s read by %s in %.1fs (%d requests)"`.

**The instructions** (`_INSTRUCTIONS`, kept byte-stable). Write them to say:
- what each intent means: add (bought, put away, stored), use (used some, or all with `all: true`: finished, gave away, threw away, out of), list (what is in a place), find (where an item is, whether there is any, how much is left), undo, done, help, other;
- that requests come in the order said;
- that when the sentence answers the assistant's question, the answer goes in `answer` (a place, one of the offered options, a number or an amount, yes or no). For "Where are you keeping …?" about several items given different places, `places` lists `{item, place}` per item. The waiting items are **never** repeated as requests;
- that places and items use the household's exact names when the same thing is meant ("fridge" means "Refrigerator", "dahi" means "Curd"), and never for something merely similar ("drill bits" is not "Drill");
- the existing item-field rules (name, quantity, unit, place, category, all).

Include about eight short examples, at least two in Indian English ("what all I have in my kitchen", "I kept two packets of milk in fridge"), one answer, one per-item places answer, and one two-request sentence.

- [ ] **Step 1: Write the failing tests** in `tests/test_parsing.py`. Replace the stage-1 tests that use `kind`. Keep the category and quantity validators.

```python
def test_system_prompt_is_stable_and_lists_places_then_items():
    a = build_messages("x", "Anything else?", ["Pantry", "Attic"], ["Rice", "Curd"])[0]["content"]
    b = build_messages("y", "Where?", ["Attic", "Pantry"], ["Curd", "Rice"])[0]["content"]
    assert a == b
    assert a.index("Attic; Pantry") < a.index("Curd; Rice")

def test_user_message_carries_the_question_and_the_sentence():
    user = build_messages("the fridge", "Where are you keeping the milk?", [], [])[1]["content"]
    assert user == 'The assistant asked: "Where are you keeping the milk?"\nThey said: "the fridge"'

def test_response_format_is_a_strict_reading_schema():
    schema = RESPONSE_FORMAT["json_schema"]["schema"]
    assert RESPONSE_FORMAT["json_schema"]["strict"] is True
    assert set(schema["required"]) == {"answer", "places", "requests"}
    request = schema["properties"]["requests"]["items"]
    assert request["properties"]["intent"]["enum"] == list(INTENTS)

def test_a_reading_with_two_requests_is_read():
    text = json.dumps({"answer": "", "places": [], "requests": [
        {"intent": "use", "items": [item("milk", all_=True)], "target": ""},
        {"intent": "add", "items": [item("milk", 2, "packet")], "target": ""}]})
    reading = read_reply(text)
    assert [r.intent for r in reading.requests] == ["use", "add"]
    assert reading.requests[0].items[0].all is True

def test_an_unknown_intent_becomes_other():
    text = json.dumps({"answer": "", "places": [], "requests": [{"intent": "Weather", "items": [], "target": ""}]})
    assert read_reply(text).requests[0].intent == "other"

def test_per_item_places_are_read():
    text = json.dumps({"answer": "", "places": [{"item": "milk", "place": "Refrigerator"}], "requests": []})
    assert read_reply(text).places[0].place == "Refrigerator"

@pytest.mark.parametrize("text", ["", "not json", '{"items": []}', '{"answer": 3, "places": [], "requests": []}'])
def test_off_schema_reading_is_rejected(text):
    assert read_reply(text) is None

def test_read_sentence_reports_the_reading_and_failures():
    # Fake client as in the stage-1 test: a good completion gives ok=True and a reading dict,
    # an off-schema one gives ok=False with reason "off-schema", and a failed call passes its reason through.
    ...
```

(`item` is the dict builder already used in this file. The last test reuses the stage-1 fake-client pattern from `test_parse_sentence_reports_engine_and_failure`.)

Also:
- In `tests/test_jobs.py`, change `test_round_trip` to submit `("I bought milk", "Anything else?", ["Pantry"], ["Rice"])` and assert that `take()` returns those four fields. Add `test_old_job_without_asked_or_items_is_read`, with JSON `{"id": "1", "kind": "add", "sentence": "x", "places": []}` giving `asked == ""` and `items == []`.
- In `tests/test_worker.py`, change `test_job_is_parsed_and_published` so it asserts the published result has `ok` and a `reading` with `requests`. The fake `read_sentence` is monkeypatched where `parse_sentence` was.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_parsing.py tests/test_jobs.py tests/test_worker.py -q`. Expected: FAIL (ImportError on `INTENTS` / `read_sentence`, then assertion failures).

- [ ] **Step 3: Implement** the interfaces above in `parsing.py`, `jobs.py` and `worker.py`. `skill.py` and `main.py` still call the old `submit(kind, …)`. Give them one-line interim calls (`store.submit(sentence, "", places, [])`) so the package imports. Task 3 and Task 5 replace them.

- [ ] **Step 4: Run** the same command. Expected: PASS. Then run the whole suite. Skill and endpoint tests that assert `seen[0].kind` or the `items` result shape may now fail. List them in the commit message; Tasks 3 to 5 rewrite them.

- [ ] **Step 5: Commit**: `git add -A src tests && git commit -m "Read every sentence into a reading: answer, places and requests"`.

---

### Task 2: Control words and a place per item

**Files:**
- Modify:
  - `src/homebox_alexa/openers.py` (shrink to the control words);
  - `src/homebox_alexa/engine.py` (add `answer_places`);
  - `tests/test_interaction_model.py` (drop the two tests that pin openers to carriers).
- Test: `tests/test_openers.py` (rewrite), `tests/test_engine_add.py`.

**Interfaces:**
- Produces, in `openers.py`:
  - the constants `STOP`, `UNDO`, `CONTINUE`, `DONE`, `HELP`, `YES` and `NO`, keeping today's values;
  - `control(text: str) -> str | None`. It returns one of those constants when the whole utterance, normalised as `_plain` does today, is a control word, and `None` otherwise.

  Remove `classify`, all opener and suffix lists, `FIND_WRAPS`, `_FIND_TRAILERS`, `ADD`, `REMOVE`, `REMOVE_ALL`, `LIST`, `FIND` and `NONE`.
- Produces, in `engine.py`: `Engine.answer_places(self, question: Question, placed: list[tuple[str, str]], last_place_id: str | None) -> Outcome`. It only handles WHERE questions. Each `(item words, place)` pair sets `place` on the first waiting item that has no place and matches by `same_name`. Then it calls `self._continue(question, last_place_id)`, which re-asks WHERE for anything still unplaced. If no pair matched, it returns `_ask(question)`.

- [ ] **Step 1: Write the failing tests.**

```python
# tests/test_openers.py
@pytest.mark.parametrize(("text", "kind"), [
    ("stop", STOP), ("Never mind", STOP), ("continue", CONTINUE), ("go on", CONTINUE),
    ("undo that", UNDO), ("that's wrong", UNDO), ("that's all", DONE), ("nothing else", DONE),
    ("help", HELP), ("yes", YES), ("yeah", YES), ("no", NO), ("nope", NO)])
def test_control_words(text, kind):
    assert control(text) == kind

@pytest.mark.parametrize("text", ["what all I have in my kitchen", "I bought milk", "the fridge",
                                  "stop the milk", "undo the rice", "yes in the fridge", ""])
def test_everything_else_is_for_the_model(text):
    assert control(text) is None

# tests/test_engine_add.py
def test_answer_places_puts_each_item_in_its_own_place(hb):
    engine = Engine(hb)
    q = engine.add([Pending("milk", 1, "packet"), Pending("eggs", 6)], None).question
    out = engine.answer_places(q, [("milk", "fridge"), ("eggs", "pantry")], None)
    assert hb.item_named("milk", "fridge").quantity == 3   # 2 already there in household()
    assert hb.item_named("eggs", "pantry") is not None
    assert "Saved" in out.speech

def test_answer_places_asks_again_for_an_item_left_out(hb):
    engine = Engine(hb)
    q = engine.add([Pending("butter", 1), Pending("jam", 1, "jar")], None).question
    out = engine.answer_places(q, [("butter", "fridge")], None)
    assert out.question.prompt == "Where are you keeping the jam?"

def test_answer_places_with_no_matching_item_asks_the_same_question(hb):
    engine = Engine(hb)
    q = engine.add([Pending("butter", 1)], None).question
    assert engine.answer_places(q, [("ghee", "fridge")], None).question.prompt == q.prompt
```

Adjust the expected quantities to the `household()` fixture (`tests/fakes.py`) when you write them. Delete `test_model_carriers_match_the_classifier` and `test_every_opener_is_a_carrier` from `tests/test_interaction_model.py`. The model's samples are frozen, and the skill rebuilds their sentences (tested in Task 3).

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_openers.py tests/test_engine_add.py tests/test_interaction_model.py -q`. Expected: FAIL on `control` / `answer_places`.
- [ ] **Step 3: Implement** both. `skill.py` still imports `openers.classify`. Keep a private interim shim in `skill.py` that returns `(control(text) or "none", "")`, so the package imports until Task 3.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**: `git commit -m "Keep only control words in openers; answer a place per item"`.

---

### Task 3: Every sentence goes through the model

**Files:**
- Modify: `src/homebox_alexa/skill.py`, `src/homebox_alexa/config.py` (`progressive_after_s`), `tests/envelopes.py` (reading builders).
- Test: `tests/test_skill.py` (rewrite the routing tests), `tests/test_config.py`.

**Interfaces:**
- Consumes: Task 1 (`JobStore.submit(sentence, asked, places, items)`, a result with a `reading` dict). Task 2 (`openers.control`, `Engine.answer_places`).
- Produces, in `config.py`: `progressive_after_s: float = 1.5`.
- Produces, in `tests/envelopes.py`:
  - `request(intent: str, *items: dict, target: str = "") -> dict`;
  - `reading(*requests: dict, answer: str = "", places: list[tuple[str, str]] = ()) -> dict`. It returns `{"ok": True, "reading": {...}, "routed_via": "m", "reason": "", "model_seconds": 0.1}`.

  Remove `parsed`.
- Produces, in `skill.py`:
  - Session keys: remove `PENDING_KIND` and `AWAITING`. Add `ASKED = "asked"` (the reprompt of the last listening turn) and `QUEUED = "queued"` (requests waiting behind a question, used in Task 4; default `[]`).
  - `_listen(handler_input, speech, reprompt)` also sets `session_attributes[ASKED] = reprompt`.
  - `OPENINGS`, used by `dispatch` to rebuild a one-shot's sentence before submitting it:

    ```python
    {ADD_INTENT: (TEXT_SLOT, "I put away"),
     USE_INTENT: (TEXT_SLOT, "I used"),
     USE_UP_INTENT: (TEXT_SLOT, "I finished"),
     LIST_INTENT: (PLACE_SLOT, "what's in"),
     FIND_INTENT: (ITEM_SLOT, "where is")}
    ```

  - `OTHER = "Sorry, I can only keep track of what's stored in the house."`, followed by the reprompt or the waiting question's prompt.
  - `_Turn.heard(sentence)`: BUSY if a job is pending, else `submit`.
  - `_Turn.submit(sentence)`:
    - submits `(sentence, attrs[ASKED] or REPROMPT, sorted place names, sorted unique item names)`;
    - item names come from `engine.hb.items()`. If Homebox is unreachable here, it raises as today, and the TurnHandler restores state and says UNREACHABLE;
    - then `deliver(first_wait_s, filler=True)`.
  - `_Turn.deliver(wait_s, filler=False)`:
    - When `filler` and `progressive_response` are both on, it first collects for `min(progressive_after_s, wait_s)`. Only if nothing has arrived does it call `progressive.send(ONE_MOMENT)`, then collect for the remainder.
    - With no result: STILL_WORKING (no elicit).
    - If the result is not ok: COULD_NOT.
    - Otherwise `self.act(result["reading"])`.
  - `_Turn.act(reading: dict)`:
    - With a question waiting: `act_on_question`.
    - Otherwise `run(requests)`, where `answer`/`places` are ignored (Review Focus 1).
  - `_Turn.act_on_question(q, reading)`:
    - If `places` is non-empty and `q.type == WHERE`, call `engine.answer_places`.
    - Else, if `answer` is non-empty, call `engine.answer(q, answer, last_place)`, then `apply` the outcome (`fresh=False`). The queued requests and the guard come in Task 4.
    - With no answer, the first request decides:
      - find or list: answered, then the question asked again (as today);
      - undo, done or help: like the control words;
      - add or use: `f"{FINISH_FIRST} {q.prompt}"`;
      - other or none: `f"{CAUGHT_NOTHING} {q.prompt}"`.
  - `_Turn.run(requests)`. In this task it handles a single request; Task 4 generalises it:
    - **add:** `engine.add(items, last_place)`;
    - **use:** `engine.remove(items)`;
    - **list:** `list_place(target)`;
    - **find:** `find(target)`;
    - **undo / done / help:** as the control words;
    - **other:** `OTHER`.

    An add or use with no named items gives `NO_ITEMS`. An empty list or find target, or no requests at all, gives `UNCLEAR`. After an add or use, `apply` sets the follow-up (`NEXT_ADD` / `NEXT_REMOVE` / `ANYTHING_ELSE`) as today.
  - `free_text(text)`: a control word behaves exactly as today (including the during-question rules: no drops a question except NEW_PLACE, yes repeats it, continue repeats it). Anything else goes to `heard(text)`.

    `yes()`, `no()` and `carry_on()` keep their behaviour. `_resume` and `_unsaved_note` drop `PENDING_KIND`.

- [ ] **Step 1: Rewrite the tests.** Every turn that used to be answered by rules is now answered by a stand-in worker returning a `reading(...)`. Keep the stage-1 test names where the behaviour is the same. Change these:
  - `test_launch_welcomes_and_listens`: assert `attributes["asked"] == REPROMPT` (instead of `awaiting`).
  - `test_new_add_while_pending_is_refused_not_superseded`: unchanged in substance.
  - `test_find_list_undo_answer_while_a_job_is_pending` becomes `test_only_control_words_answer_while_a_job_is_pending`: "where is the drill" gets BUSY and queues nothing, and "undo that" still answers.
  - `test_job_carries_place_names` becomes `test_job_carries_places_items_and_what_was_asked`: `seen[0].places` and `seen[0].items` are sorted and non-empty, and `seen[0].asked == REPROMPT` on the first turn and `== NEXT_ADD` after a save.
  - `test_intents_send_their_sentences` becomes `test_one_shot_intents_rebuild_their_sentence`, parametrised over `OPENINGS`. For example, `("UseIntent", "text", "two eggs")` sends `"I used two eggs"`, `("ListPlaceIntent", "place", "the fridge")` sends `"what's in the fridge"`, and `("FindIntent", "item", "the drill")` sends `"where is the drill"`.
  - `test_next_item_without_opener_is_an_add` and `..._after_a_removal_is_a_removal` become `test_the_last_question_goes_with_the_next_sentence`: after a save, the job for "a jar of jam" carries `asked == NEXT_ADD`.
  - **The story tests** (`add_story_one_by_one`, `use_up_story`, `list_story…`, `find_story`, `same_place…`, `unknown_place…`, `how_much…`, `undo_after_two_item_add`, `undo_covers_place_created_in_the_chain`, …): every non-control turn gets a worker reading.
    - "The fridge" in reply to WHERE becomes `reading(answer="Refrigerator")`.
    - "What's in the fridge" becomes `reading(request("list", target="the fridge"))`.
    - "Two eggs" to HOW_MUCH becomes `reading(answer="2")`.

    The expected speech strings are unchanged. That is the proof that the engine is untouched.
  - Free-text yes and no to "Should I add it?" stay control words (no worker).
  - **New tests:**

```python
def test_what_all_i_have_in_my_kitchen_lists_it(session, store):
    turn, seen = with_worker(store, reading(request("list", target="my kitchen")),
                             lambda: session.answer("what all I have in my kitchen"))
    assert seen[0].sentence == "what all I have in my kitchen"
    assert turn.speech.startswith("In the kitchen:")

def test_free_worded_answer_goes_through_the_model(session, store, hb):
    with_worker(store, reading(request("add", item("butter", 1))), lambda: session.answer("got some butter"))
    turn, seen = with_worker(store, reading(answer="Refrigerator"), lambda: session.answer("in the fridge I think"))
    assert seen[0].asked == "Where are you keeping the butter?"
    assert turn.speech.startswith("Saved 1 butter, in the refrigerator.")

def test_answer_without_a_question_is_ignored(session, store, hb):
    turn, _ = with_worker(store, reading(answer="Refrigerator"), lambda: session.answer("the fridge"))
    assert turn.speech == UNCLEAR
    assert hb.writes == []

def test_new_add_while_a_question_waits_is_finish_this_first(session, store):
    with_worker(store, reading(request("add", item("butter", 1))), lambda: session.answer("got butter"))
    turn, _ = with_worker(store, reading(request("add", item("jam", 1))), lambda: session.answer("and jam"))
    assert turn.speech == f"{FINISH_FIRST} Where are you keeping the butter?"

def test_other_says_what_it_can_do(session, store):
    turn, _ = with_worker(store, reading(request("other")), lambda: session.answer("what's the weather"))
    assert turn.speech == f"{OTHER} {REPROMPT}"

@pytest.mark.parametrize("bad", [request("add"), request("find", target=""), request("list", target="")])
def test_malformed_requests_never_crash(session, store, hb, bad):
    turn, _ = with_worker(store, reading(bad), lambda: session.answer("hmm"))
    assert turn.listens and hb.writes == []

def test_one_moment_only_when_the_model_is_slow(session, store, monkeypatch, settings):
    sent = []
    monkeypatch.setattr(skill_module.progressive, "send", lambda hi, speech: sent.append(speech))
    with_worker(store, reading(request("find", target="drill")), lambda: session.answer("where's my drill"))
    assert sent == []
    settings.progressive_after_s = 0.1   # settings fixture is the one the skill was built with
    with_worker(store, reading(request("find", target="drill")), lambda: session.answer("drill?"), delay_s=0.4)
    assert sent == [ONE_MOMENT]
```

  The conftest `settings` fixture must have `progressive_response=True` for the last test, or the test sets it. Check how `skill` is built from `settings`. If the settings object is copied, build a fresh skill in the test.

  In `tests/test_config.py`, assert `PROGRESSIVE_AFTER_S` is read from the environment, as the other knobs are.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_skill.py tests/test_config.py -q`. Expected: FAIL. The rewritten tests fail on the reading shape, `asked`, `OPENINGS` and `progressive_after_s`.
- [ ] **Step 3: Implement** the interfaces above in `skill.py` and `config.py`. Update the module docstring's state list.
- [ ] **Step 4: Run** the whole suite. Expected: everything passes except `tests/test_endpoint.py` parse tests, if any still assert the stage-1 shape (Task 5). Also run ruff.
- [ ] **Step 5: Commit**: `git commit -m "Send every sentence but control words to the model"`.

---

### Task 4: Several requests in one sentence

**Files:**
- Modify: `src/homebox_alexa/skill.py`.
- Test: `tests/test_skill.py`.

**Interfaces:**
- Consumes: Task 3's `run`, `act_on_question`, `QUEUED`.
- Produces the generalised `_Turn.run(requests: list[dict], fresh: bool = True, said: list[str] | None = None)`. It runs the requests in order:

```text
spoken = list(said or [])
if fresh and any(r.intent in (add, use) for r in requests): attrs[UNDO] = []
for index, r in enumerate(requests):
    try: outcome/speech for r (Task 3's cases)
    except PartlySaved as exc: attrs[UNDO] += exc.undo; return listen(join(spoken + [PARTLY_SAVED]))
    except HomeboxUnavailable:
        if nothing from this sentence was saved yet: raise          # TurnHandler restores, as today
        return listen(join(spoken + [UNREACHABLE, "The rest wasn't saved."]))
    record outcome.undo, saved and last place (as apply does today)
    if outcome.question:
        attrs[QUESTION] = question; attrs[QUEUED] = requests[index + 1:]
        attrs[SAID] = description of what is still unsaved (below)
        return listen(join(spoken + [outcome.speech]), question.prompt)
    spoken.append(outcome.speech)       # done/undo/help/other handled as in Task 3; done ends the session after speaking spoken
attrs[QUEUED] = []
return listen(join(spoken + [follow_up]), follow_up)   # follow_up from the last add/use, else ANYTHING_ELSE
```

- In `act_on_question`, an answer that resolves the question (the outcome has no new question):
  - continues with `run(attrs[QUEUED] + extra, fresh=False, said=[outcome.speech])`;
  - **guard:** `extra` is the reading's add and use requests, minus any whose item names match (`same_name`) an item waiting on the question;
  - non-add/use extras (list, find) are kept in order.

  If the outcome has a new question, the extras are appended to `QUEUED`.
- What is still unsaved:
  - `SAID` becomes `" and ".join(display(name))` over the waiting question's items plus the queued requests' items, for example `"milk and bread"`;
  - this applies only when part of the sentence was already saved, otherwise `SAID` keeps the sentence;
  - `_unsaved_note` carries `"queued": attrs[QUEUED]`, and `_resume` restores it with the question.
- Stop, done, undo, and "no" that drops a question all clear `QUEUED`:
  - **goodbye:** treats a non-empty `QUEUED` like a pending question ("Your last one wasn't saved.");
  - **undo:** takes back the sentence's record, as today, and says what it left out.

- [ ] **Step 1: Write the failing tests.**

```python
def test_two_requests_in_one_sentence(session, store, hb):
    turn, _ = with_worker(store, reading(
        request("use", item("milk", all_=True)),
        request("add", item("milk", 2, "packet", "fridge"))),
        lambda: session.answer("I finished the milk and bought two new packets in the fridge"))
    assert "no milk left" in turn.speech.lower() or "milk" in turn.speech   # use read-back first
    assert turn.speech.endswith(NEXT_ADD)
    assert hb.item_named("milk", "fridge").quantity == 2

def test_undo_takes_back_the_whole_sentence(session, store, hb):
    # same two-request sentence, then "undo that": milk is back to its quantity before the sentence
    ...

def test_a_question_in_the_second_request_waits_and_the_rest_follows(session, store, hb):
    with_worker(store, reading(request("add", item("butter", 1, place="fridge")),
                               request("add", item("jam", 1, "jar")),
                               request("find", target="drill")),
                lambda: session.answer("butter in the fridge, a jar of jam, and where's my drill"))
    assert session.attributes["question"]["prompt"] == "Where are you keeping the jam?"
    assert len(session.attributes["queued"]) == 1
    turn, _ = with_worker(store, reading(answer="Pantry"), lambda: session.answer("pantry"))
    assert "Saved 1 jar of jam, in the pantry." in turn.speech and "drill" in turn.speech.lower()
    assert session.attributes["queued"] == []

def test_restated_answer_is_not_saved_twice(session, store, hb):
    with_worker(store, reading(request("add", item("butter", 2))), lambda: session.answer("two butter"))
    turn, _ = with_worker(store, reading(request("add", item("butter", 2, place="fridge")), answer="Refrigerator"),
                          lambda: session.answer("put the two butter in the fridge"))
    assert hb.item_named("butter", "fridge").quantity == 2

def test_new_request_in_an_answer_runs_after(session, store, hb):
    with_worker(store, reading(request("add", item("butter", 1))), lambda: session.answer("butter"))
    turn, _ = with_worker(store, reading(request("add", item("bread", 1, place="kitchen rack")), answer="Refrigerator"),
                          lambda: session.answer("the fridge, and I also got bread for the rack"))
    assert hb.item_named("butter", "fridge") and hb.item_named("bread", "rack")

def test_homebox_down_on_the_second_request_keeps_the_first(session, store, hb):
    hb.write_budget = 1          # tests/fakes.py: the second write fails
    turn, _ = with_worker(store, reading(request("add", item("butter", 1, place="fridge")),
                                         request("add", item("jam", 1, "jar", "pantry"))),
                          lambda: session.answer("butter in the fridge and jam in the pantry"))
    assert turn.speech.startswith("Saved 1 butter, in the refrigerator.")
    assert "The rest wasn't saved." in turn.speech
    assert session.attributes["undo"]          # undo can take the butter back

@pytest.mark.parametrize("ender", ["stop", "undo that", "no"])
def test_ending_with_requests_queued_drops_them(session, store, hb, ender):
    # sentence with a question in request 1 and a queued request 2; the ender clears question and queue;
    # "stop" says NOT_SAVED; nothing from request 2 is written
    ...

def test_walk_away_note_names_what_is_still_unsaved(session, store, hb):
    # request 1 saved, request 2 asks where; session ends -> next launch says
    # "Home Box here. Your last one wasn't saved: jam." and asks the question again
    ...

def test_session_attributes_stay_small_with_queued_requests(...)  # extend the stage-1 4 KB test
```

  Fill in the elided bodies with the patterns above. Check `tests/fakes.py` for the exact name of the write-failure knob (`write_budget` / `write_failures`).

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_skill.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** the generalised `run`, the queue, the guard and the note changes.
- [ ] **Step 4: Run** the whole suite and ruff. Expected: PASS, apart from Task 5's endpoint tests if still on the old shape.
- [ ] **Step 5: Commit**: `git commit -m "Handle several requests in one sentence"`.

---

### Task 5: `/parse` returns the reading; the wording check

**Files:**
- Modify: `src/homebox_alexa/main.py`.
- Create:
  - `src/homebox_alexa/wording.py`;
  - `deploy/wording.txt` (at least 40 cases).
- Test: `tests/test_endpoint.py`, `tests/test_wording.py` (new).

**Interfaces:**
- Produces, in `main.py`:
  - `ParseRequest(utterance: str (min 1), asked: str = "")`, with no `kind`;
  - `_RESULT_KEYS = ("ok", "reading", "routed_via", "reason", "model_seconds")`;
  - `_parse` submits `(utterance, asked, place names, item names)`. Item names come from `hb.items()`, and an unreachable Homebox gives `[]`, as places do;
  - the token-before-body rule is kept.
- Produces, in `wording.py`:
  - `Case(expected: list[str], asked: str, sentence: str)`.
  - `load_cases(text: str) -> list[Case]`. The format is one case per line, `expected | asked | sentence`, where `expected` is comma-separated (`list`, `add,use`, `answer`, `answer,add`). Blank lines and `#` comments are skipped.
  - `intents_of(reading: dict) -> list[str]`: `["answer"]` if `answer` or `places` is non-empty, then each request's intent in order.
  - `main(argv=None) -> int`. It reads the cases from stdin, POSTs each to `http://127.0.0.1:8080/parse/{settings.endpoint_token}` with httpx (timeout `lan_wait_s + 5`), and prints `ok` or `MISMATCH expected=… got=… : sentence`. It ends with `N/M as expected`, and returns 1 if any case mismatched.
  - Run it as `docker compose exec -T api python -m homebox_alexa.wording < deploy/wording.txt`.

- [ ] **Step 1: Write the failing tests.**

```python
# tests/test_endpoint.py: change the parse tests to the reading shape
def test_parse_returns_the_reading_engine_and_timing(build_main):
    # RESULT = {"ok": True, "reading": {...two requests...}, "routed_via": "m", "reason": "", "model_seconds": 0.4}
    # POST {"utterance": "...", "asked": "Anything else?"} -> body["reading"] == RESULT["reading"]; seen[0].asked == "Anything else?"
    ...
def test_parse_sends_place_and_item_names(build_main): ...   # seen[0].items includes "Rice"
# test_parse_validates_its_input: drop the "kind": "eat" case; an unknown extra field is ignored

# tests/test_wording.py
def test_cases_are_loaded():
    cases = load_cases("# c\nlist | | what all I have in my kitchen\nanswer | Where are you keeping the milk? | fridge\n")
    assert [c.expected for c in cases] == [["list"], ["answer"]]
    assert cases[1].asked == "Where are you keeping the milk?"

def test_intents_of_a_reading():
    assert intents_of({"answer": "", "places": [], "requests": [{"intent": "use"}, {"intent": "add"}]}) == ["use", "add"]
    assert intents_of({"answer": "", "places": [{"item": "milk", "place": "Refrigerator"}], "requests": []}) == ["answer"]

def test_the_shipped_cases_cover_the_spec():
    cases = load_cases((ROOT / "deploy" / "wording.txt").read_text())
    assert len(cases) >= 40
    assert any(c.expected == ["answer"] for c in cases)
    assert any(len(c.expected) >= 2 for c in cases)
    assert any("what all" in c.sentence.lower() for c in cases)
```

  The cases file must include:
  - every story, in American and Indian-English wording;
  - "dahi"/"curd" style synonyms;
  - an answer to each question type (where, which place, new place yes/no, clash number, which item, how much);
  - a per-item places answer;
  - at least three two-request sentences;
  - "other" sentences;
  - statements that look like questions and questions that look like statements ("do we have milk", "I need milk" → `other`).

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_endpoint.py tests/test_wording.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `main.py`, `wording.py` and `deploy/wording.txt`.
- [ ] **Step 4: Run** the whole suite and ruff. Expected: **all pass.**
- [ ] **Step 5: Commit**: `git commit -m "Return the reading from /parse and add the wording check"`.

---

### Task 6: Docs, manifest and the stage-1 pointer

**Files:**
- Modify:
  - `homebox-alexa/CLAUDE.md`;
  - `homebox-alexa/README.md`;
  - `homebox-alexa/deploy/DEPLOY.md`;
  - `homebox-alexa/alexa/skill-manifest.example.json`;
  - `CLAUDE.md` (the root layout row);
  - `docs/superpowers/specs/2026-12-12-home-box-design.md`, plus its untracked copies `home-box-plan.md` and `~/.claude/plans/first-show-me-the-lazy-russell.md`, kept identical.

**What to change:**
- **`homebox-alexa/CLAUDE.md`:**
  - "What This Is": every sentence except control words is read by the model, and listing and finding do use it now.
  - "Where the Code Lives": `openers.py` now holds the control words, `parsing.py` holds the reading, and `wording.py` is new.
  - "The Asynchronous Turn": BUSY covers every sentence. Nothing but control words answers without the model. "One moment" only after `PROGRESSIVE_AFTER_S`.
  - The state table: remove `pending_kind` and `awaiting`, and add `asked` and `queued`.
  - The sentence-resolution property now holds **per request**.
  - "Alexa Interaction Model": the samples are frozen and no longer pinned to code. The content intents' sentences are rebuilt from `OPENINGS`.
  - "The Model": the prompt carries item names too.
- **`DEPLOY.md`:**
  - Step 7's script uses `build_messages(sentence, asked, places, items)` and prints `read_reply(content).model_dump()`. A `None` reply prints OFF-SCHEMA as now.
  - Step 8's body is `{"utterance": …, "asked": …}` and the response shows `reading`.
  - Add a step "Check the wording" with the `wording.py` command, to run after any model or prompt change.
  - Step 11 adds the device checks from the spec: your own phrasings, a free-worded answer to each question, a two-request sentence then "undo that", and one of today's one-shots.
- **The manifest:** both locales' `summary` and `description` stop saying that only add/use sentences go to the model and that finding and listing never leave the house. They now say that everything said to Home Box, and the names of the items, is read by a language model through the household's FreeLLMAPI, which may route it to a third-party cloud AI provider. Keep "Home Box" as the skill's name there.
- **The stage-1 spec (all three copies):** add under the title the line "Amended by `2026-12-18-home-box-free-wording-design.md` (free wording): where they disagree, that one wins."

- [ ] **Step 1:** Make the edits.
- [ ] **Step 2: Run** the suite (`test_interaction_model.py` reads the manifest's example phrases) and the leak grep: `git diff | grep -n -i -E "<real-tunnel-domain>|amzn1\.ask|hb_[A-Za-z0-9]{6}|[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}"`. Expected: tests pass, and the grep finds nothing.
- [ ] **Step 3: Check** that the three stage-1 spec copies are still identical in body: `diff <(sed 1,3d docs/superpowers/specs/2026-12-12-home-box-design.md) <(sed 1,3d home-box-plan.md)`.
- [ ] **Step 4: Commit**: `git commit -m "Describe free wording in the docs and the skill description"`.
