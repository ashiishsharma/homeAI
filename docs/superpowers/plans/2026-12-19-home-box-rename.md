# Renaming a Stored Item Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Say "change the chilli in the fridge to green chilli" and have Home Box rename that item in Homebox, read the rename back, and undo it on "undo that".

**Architecture:**
- The model gets a new request kind, `rename`. Its `items` hold the item as stored, with a place if said, and its `target` holds the new name.
- The skill acts on a rename only if the sentence has a renaming word.
- The engine matches the item the way using up does (place narrowing, a which-one question) and refuses a name already used in that place.
- The Homebox client renames by reading the whole entity and PUTting it back with only the name changed, because PATCH can't change a name.

**Tech Stack:** Python 3.11 in the containers (3.14 venv locally), ask-sdk, httpx, pydantic, pytest, respx, fakeredis.

**Spec:** `docs/superpowers/specs/2026-12-19-home-box-rename-design.md`, which amends `2026-12-12-home-box-design.md` and `2026-12-18-home-box-free-wording-design.md`. Also read `homebox-alexa/CLAUDE.md`.

All paths below are relative to `homebox-alexa/`. Run commands from there. Branch `home-box`.

## Global Constraints

- The read-back is "Renamed the chilli in the refrigerator to green chilli." The follow-up after a rename is "Anything else?".
- Only the name changes. Quantity, unit (the custom field `Unit`), place, tags, notes, prices, purchase, warranty and sold details survive. Attachments are not sent.
- The new name is kept as said, without a leading article, and stored with a capital first letter, like a new item ("Green chilli").
- Not found: "I don't have any chilli recorded."
- Several matches: the which-one question as using up asks it, "The chilli in the refrigerator or the kitchen rack?".
- A name already used by another item in the same place: "You already have green chilli in the refrigerator, so I've left the chilli as it is." Nothing is written.
- "Undo that" puts the old name back.
- While another question waits, a rename gets "Let's finish this first.", like an add or a use. After a "no", it runs.
- A rename the model reads counts only if the sentence has a renaming word.
- The prompt gets one line describing `rename`, with no example: not in its Examples list, and no sample sentence quoted in the line (qwen2.5:7b is swayed by examples).
- Non-goals:
  - renaming places;
  - a one-shot "ask home box to rename …" (`alexa/interaction-model.json` is untouched);
  - merging two items.
- The repo is public. No real hostnames, tokens or tunnel names go in any file.
- Commits carry no Co-Authored-By trailer. The user runs `git push`.

## Review Focus

1. **The model returns the new name with an article** ("to the green chilli"). It is stored as "Green chilli", never "The green chilli". Pinned in Task 2.
2. **Homebox goes down while a rename is read.** "I can't reach the inventory right now. Your last one wasn't saved." Nothing is written, so a rename counts as a write in `_writes`. Pinned in Task 4.
3. **A rename and an add in one sentence** ("change chilli to green chilli and I bought onions"). Both run in order, and the follow-up is the add's "What else did you buy?". Pinned in Task 4.
4. **The session ends while a rename's which-one question waits.** The note for the next launch is left, as for an add or use-up question. Pinned in Task 4.
5. **The model swaps the old and new names.** The wording check's intent-only comparison would pass such a reading, so rename lines are scored on what is renamed to what (`rename@chilli>green chilli`). Pinned in Task 3.

---

### Task 1: Homebox client renames by writing the whole entity back

**Files:**
- Modify: `src/homebox_alexa/homebox.py`: the module docstring's PUT bullet, plus a new method after `set_quantity`.
- Modify: `tests/fakes.py`: a new method after `set_quantity`.
- Test: `tests/test_homebox.py`

**Interfaces:**
- Produces: `HomeboxClient.rename_item(self, item_id: str, name: str) -> None`, which raises `HomeboxUnavailable` on any failure. Also `FakeHomebox.rename_item(item_id, name)`, which records `("rename_item", item_id, stored)` in `writes`, where `stored` has a capital first letter. It goes through `_check_write`.

- [ ] **Step 1: Write the failing tests** in `tests/test_homebox.py`:

```python
FULL = {
    "id": "c", "name": "Chilli", "description": "", "quantity": 100,
    "notes": "from the market", "purchasePrice": 40, "purchaseFrom": "Sabzi mandi",
    "purchaseDate": "2026-12-01T00:00:00Z", "insured": False, "archived": False,
    "assetId": "000-001", "serialNumber": "", "modelNumber": "", "manufacturer": "",
    "lifetimeWarranty": False, "warrantyExpires": "0001-01-01T00:00:00Z",
    "warrantyDetails": "", "soldTo": "", "soldPrice": 0, "soldNotes": "",
    "soldDate": "0001-01-01T00:00:00Z", "syncChildEntityLocations": False,
    "fields": [{"id": "f1", "type": "text", "name": "Unit", "textValue": "g",
                "numberValue": 0, "booleanValue": False}],
    "tags": [{"id": "t1", "name": "Groceries"}],
    "parent": {"id": "fridge", "name": "Refrigerator"},
    "location": {"id": "fridge", "name": "Refrigerator"},
    "entityType": {"id": "item-type", "isLocation": False},
    "attachments": [{"id": "a1"}], "createdAt": "x", "updatedAt": "y",
    "children": [], "imageId": "", "thumbnailId": "", "itemCount": 0, "totalPrice": 0,
}
UPDATE_KEYS = {  # repo.EntityUpdate in v0.27.1's swagger
    "archived", "assetId", "description", "entityTypeId", "fields", "id", "insured",
    "lifetimeWarranty", "locationId", "manufacturer", "modelNumber", "name", "notes",
    "parentId", "purchaseDate", "purchaseFrom", "purchasePrice", "quantity",
    "serialNumber", "soldDate", "soldNotes", "soldPrice", "soldTo",
    "syncChildEntityLocations", "tagIds", "warrantyDetails", "warrantyExpires",
}

@respx.mock
def test_rename_item_writes_back_every_field_with_only_the_name_changed(settings):
    respx.get(f"{API}/entities/c").mock(return_value=httpx.Response(200, json=FULL))
    put = respx.put(f"{API}/entities/c").mock(return_value=httpx.Response(200, json={}))
    HomeboxClient(settings).rename_item("c", "green chilli")
    body = json.loads(put.calls.last.request.content)
    assert set(body) <= UPDATE_KEYS
    assert body["name"] == "Green chilli"
    assert body["tagIds"] == ["t1"] and body["parentId"] == "fridge"
    assert body["entityTypeId"] == "item-type"
    assert body["fields"] == FULL["fields"]
    for key in ("quantity", "notes", "purchasePrice", "purchaseFrom", "purchaseDate",
                "assetId", "warrantyExpires", "soldDate"):
        assert body[key] == FULL[key]

@respx.mock
def test_rename_item_failure_is_unavailable(settings):
    respx.get(f"{API}/entities/c").mock(return_value=httpx.Response(200, json=FULL))
    respx.put(f"{API}/entities/c").mock(return_value=httpx.Response(500))
    with pytest.raises(HomeboxUnavailable):
        HomeboxClient(settings).rename_item("c", "green chilli")
```

(Use the file's existing imports and `API` constant. Add `json` and `pytest` imports if they are missing.)

- [ ] **Step 2: Run them and watch them fail**

Run: `.venv/bin/python -m pytest tests/test_homebox.py -q -k rename`
Expected: FAIL with `AttributeError: ... 'rename_item'`.

- [ ] **Step 3: Implement `rename_item` in `homebox.py`.**
  - `GET /entities/{id}`.
  - Copy every key of the response that is in a module constant `_UPDATE_KEYS`, which lists the 24 keys shared by `repo.EntityOut` and `repo.EntityUpdate`: the test's `UPDATE_KEYS` minus `entityTypeId`, `parentId` and `tagIds`.
  - Map `tags` to `tagIds` (their ids), `parent.id` to `parentId`, and `entityType.id` to `entityTypeId`. Leave out a mapped key whose source is missing.
  - Set `name` to the new name with a capital first letter, the same way `create_item` builds `stored`.
  - `PUT` the result.
  - Update the docstring's PUT bullet: PUT is sent for an item just created, or to rename one, and then only with the item read back whole first. This is the same round trip the web UI makes.
  - Add `FakeHomebox.rename_item` as given in Interfaces.

- [ ] **Step 4: Run the tests and watch them pass**

Run: `.venv/bin/python -m pytest tests/test_homebox.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/homebox_alexa/homebox.py tests/fakes.py tests/test_homebox.py
git commit -m "Rename a Homebox item by writing it back whole"
```

### Task 2: The engine renames, asks which, refuses a clash, and undoes

**Files:**
- Modify: `src/homebox_alexa/engine.py`. Touches `Pending`, `_continue`, `_reverse`, `remove` (to share the matching), `undo`, and adds a new `rename` method.
- Create: `tests/test_engine_rename.py`

**Interfaces:**
- Consumes: `hb.rename_item(item_id, name)` from Task 1.
- Produces:
  - `Pending.new_name: str = ""` (it round-trips through `to_dict`/`from_dict`).
  - `Engine.rename(self, p: Pending) -> Outcome`, which renames the item `p` names to `p.new_name`.
  - An answered which-one question with `kind == "rename"` continues to `rename(q.items[0])`.
  - The undo op `{"op": "rename", "id": str, "name": <new name, lower case>, "before": <old stored name>}`.
  - `Outcome.saved` is 0 for a rename.

- [ ] **Step 1: Write the failing tests** in `tests/test_engine_rename.py`. Use the `hb` fixture (the standard household), plus `def chilli(place="", new="green chilli"): p = Pending.from_parsed({"name": "chilli", "place": place}); p.new_name = new; return p`.

```python
def test_rename_changes_only_the_name(hb):
    cid = hb.add_item("Chilli", 100, "fridge", "g")
    out = Engine(hb).rename(chilli())
    assert out.speech == "Renamed the chilli in the refrigerator to green chilli."
    item = hb.item_map[cid]
    assert (item.name, item.quantity, item.parent_id, hb.units[cid]) == ("Green chilli", 100, "fridge", "g")
    assert hb.writes == [("rename_item", cid, "Green chilli")]
    assert out.undo == [{"op": "rename", "id": cid, "name": "green chilli", "before": "Chilli"}]
    assert out.saved == 0

def test_rename_drops_a_leading_article_from_the_new_name(hb):
    cid = hb.add_item("Chilli", 1, "fridge")
    Engine(hb).rename(chilli(new="the green chilli"))
    assert hb.item_map[cid].name == "Green chilli"

def test_rename_a_place_said_narrows_the_match(hb):
    fridge = hb.add_item("Chilli", 1, "fridge"); rack = hb.add_item("Chilli", 1, "rack")
    Engine(hb).rename(chilli(place="fridge"))
    assert hb.item_map[fridge].name == "Green chilli" and hb.item_map[rack].name == "Chilli"

def test_rename_in_two_places_asks_which_then_renames_the_one_chosen(hb):
    fridge = hb.add_item("Chilli", 1, "fridge"); rack = hb.add_item("Chilli", 1, "rack")
    engine = Engine(hb)
    asked = engine.rename(chilli())
    assert (asked.question.type, asked.question.kind) == (WHICH_ITEM, "rename")
    assert asked.speech == "The chilli in the refrigerator or the kitchen rack?"
    assert hb.writes == []
    out = engine.answer(Question.from_dict(asked.question.to_dict()), "the kitchen rack", None)
    assert out.speech == "Renamed the chilli in the kitchen rack to green chilli."
    assert hb.item_map[rack].name == "Green chilli" and hb.item_map[fridge].name == "Chilli"

def test_rename_unknown_item_says_so(hb):
    out = Engine(hb).rename(chilli())
    assert out.speech == "I don't have any chilli recorded." and hb.writes == []

def test_rename_a_run_out_item(hb):
    Engine(hb).rename(Pending(name="paneer", new_name="malai paneer"))
    assert hb.item_named("malai paneer", "fridge").quantity == 0

def test_rename_onto_a_name_used_in_the_same_place_changes_nothing(hb):
    hb.add_item("Chilli", 1, "fridge"); hb.add_item("Green chilli", 2, "fridge")
    out = Engine(hb).rename(chilli())
    assert out.speech == ("You already have green chilli in the refrigerator, "
                          "so I've left the chilli as it is.")
    assert hb.writes == [] and out.undo == []

def test_rename_onto_a_name_used_in_another_place_is_fine(hb):
    cid = hb.add_item("Chilli", 1, "fridge"); hb.add_item("Green chilli", 2, "rack")
    Engine(hb).rename(chilli())
    assert hb.item_map[cid].name == "Green chilli"

def test_rename_to_the_same_name_changes_nothing(hb):
    hb.add_item("Chilli", 1, "fridge")
    out = Engine(hb).rename(chilli(new="chilli"))
    assert out.speech == "It's already called chilli." and hb.writes == []

def test_undo_a_rename_puts_the_old_name_back(hb):
    cid = hb.add_item("Chilli", 1, "fridge")
    engine = Engine(hb)
    out = engine.rename(chilli())
    assert engine.undo(out.undo) == "Undone. The green chilli is called chilli again."
    assert hb.item_map[cid].name == "Chilli"

def test_taking_back_a_rename_never_deletes_the_item(hb):
    cid = hb.add_item("Green chilli", 1, "fridge")
    Engine(hb)._rollback([{"op": "rename", "id": cid, "name": "green chilli", "before": "Chilli"}])
    assert hb.item_map[cid].name == "Chilli"
```

- [ ] **Step 2: Run them and watch them fail**

Run: `.venv/bin/python -m pytest tests/test_engine_rename.py -q`
Expected: FAIL. `Pending` has no `new_name`, and `Engine` has no `rename`.

- [ ] **Step 3: Implement.**
  - Move `remove`'s item matching (`find_items`, then narrowing by `p.place` through `match_places`/`descendants`, falling back to all matches) into `Engine._matching(self, p: Pending, stock: list[Item], places: list[Place]) -> list[Item]`. `remove` and `rename` both use it, and `remove`'s tests must still pass.
  - `rename` follows `remove`'s shape:
    - `target_id is None` means look the item up.
    - Several matches give a `WHICH_ITEM` question with `kind="rename"`, `items=[p]`, `options` set to the match ids, `subject="0"`, and the prompt from `_which_item_prompt`.
    - Then compare `display(p.new_name)` with the item's name using `same_name`. That covers "already called" and the clash with another item in the same `parent_id`.
    - Then `hb.rename_item`.
  - Name forms:
    - The old name is spoken as `item.name.lower()`.
    - The new name is spoken as `display(new).lower()`.
    - The place is `self._where(item, places)`.
  - `_continue`: `kind == "rename"` calls `self.rename(q.items[0])`.
  - `_reverse`: a `rename` op calls `hb.rename_item(op["id"], op["before"])`. It must never fall through to `delete`.
  - `undo`: a `rename` op renames back and adds the line `f"The {op['name']} is called {op['before'].lower()} again."` to the lines after "Undone.".

- [ ] **Step 4: Run the tests and watch them pass, then run the whole suite**

Run: `.venv/bin/python -m pytest tests/test_engine_rename.py tests/test_engine_remove.py tests/test_engine_find_list_undo.py -q && .venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/homebox_alexa/engine.py tests/test_engine_rename.py
git commit -m "Rename an item in the engine, with which-one, clash and undo"
```

### Task 3: The model can read a rename, and the wording check scores it

This task is the prompt change the spec gates on the wording check. Keep it in its own commit, so it can be reverted alone if the check gets worse.

**Files:**
- Modify: `src/homebox_alexa/parsing.py`: `INTENTS`, plus one line in `_INSTRUCTIONS` after the `find` line.
- Modify: `src/homebox_alexa/wording.py`: `places_of`, plus its docstring.
- Modify: `deploy/wording.txt`: the header's intent list and `@` note, plus a new `# --- renaming ---` section before the `@` cases.
- Test: `tests/test_parsing.py`, `tests/test_wording.py`

**Interfaces:**
- Produces:
  - `parsing.INTENTS` with `"rename"` inserted before `"undo"`.
  - The reading shape `{"intent": "rename", "items": [<the item as stored, with its place if said>], "target": <new name>}`.
  - `places_of` gives a rename the token `"<old>><new>"`: both lower case, a leading article dropped (`engine.display`), and the old name taken from the request's first item.

- [ ] **Step 1: Write the failing tests**

In `tests/test_parsing.py`:

```python
def test_rename_is_a_known_intent_in_the_schema_and_prompt():
    assert "rename" in INTENTS
    enum = RESPONSE_FORMAT["json_schema"]["schema"]["properties"]["requests"]["items"]["properties"]["intent"]["enum"]
    assert "rename" in enum
    system = build_messages("x", "", [], [])[0]["content"]
    assert "- rename:" in system
    examples = system.split("Examples")[1]
    assert "rename" not in examples  # no example, by the spec
```

Also add `read_reply` of `{"answer":"","places":[],"requests":[{"intent":"rename","items":[{"name":"chilli","quantity":null,"unit":"","place":"","category":"Groceries","all":false}],"target":"green chilli"}]}`. It keeps intent `rename` and target `green chilli`.

In `tests/test_wording.py`:

```python
def test_a_rename_is_scored_on_what_is_renamed_to_what():
    reading = {"answer": "", "places": [], "requests": [
        {"intent": "rename", "items": [{"name": "Chilli", "place": "Refrigerator"}], "target": "the Green Chilli"}]}
    said = "change the chilli in the fridge to green chilli"
    assert places_of(reading, REPROMPT, [], said) == ["chilli>green chilli"]
```

Extend `test_the_shipped_cases_cover_the_spec`. It now requires `"rename"` among the intents, and at least four cases whose expected intents are exactly a `rename@…` token.

- [ ] **Step 2: Run them and watch them fail**

Run: `.venv/bin/python -m pytest tests/test_parsing.py tests/test_wording.py -q`
Expected: FAIL on the new tests.

- [ ] **Step 3: Implement.**
  - Add the prompt line:
    `- rename: they correct or change the name of something already stored. items: the item as stored now, with its place if said. target: the new name.`
  - The line quotes no sample sentence. The spec says no example, and an inline quote would be one.
  - Make no change to the Examples list.
  - Add the `rename` branch to `places_of`.
  - Add five cases to `wording.txt`, plus the header note that `rename@old>new` scores what is renamed to what:

```text
rename@chilli>green chilli | What did you put away, use up, or want to find? | rename the chilli to green chilli
rename@chilli>green chilli | Anything else? | change the chilli in the fridge to green chilli
rename@chilli>green chilli | What did you put away, use up, or want to find? | the chilli is actually green chilli
rename@drill>bosch drill | Anything else? | call the drill the bosch drill
rename@chilli>green chilli | What did you put away, use up, or want to find? | chilli ka naam green chilli kar do
```

- [ ] **Step 4: Run the tests and watch them pass, then run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass. A rename reading is still `other` to the skill until Task 4, but no test depends on that.

- [ ] **Step 5: Commit**

```bash
git add src/homebox_alexa/parsing.py src/homebox_alexa/wording.py deploy/wording.txt tests/test_parsing.py tests/test_wording.py
git commit -m "Let the model read a rename, and score rename lines in the wording check"
```

### Task 4: The skill runs a rename, guarded by a renaming word

**Files:**
- Modify: `src/homebox_alexa/skill.py`:
  - the module docstring's intent list;
  - a new `_RENAME_WORDS` and `_asks_rename` beside `_UNDO_WORDS` and `_asks_undo`;
  - `_requests`;
  - `_writes`;
  - `_EXTRA_INTENTS`;
  - the `finish_first` loop in `act_on_question`;
  - `resolved`;
  - `run`;
  - `_unsaved_note`.
- Test: `tests/test_skill.py`, `tests/test_wording.py`

**Interfaces:**
- Consumes: `Engine.rename(p)` and `Pending.new_name` (Task 2), `"rename"` in `INTENTS` (Task 3).
- Produces: `_asks_rename(said: str) -> bool`. Empty `said` counts as true, as in `_asks_undo`. `_RENAME_WORDS` is `rename, renamed, name, named, naam, call, called, change, changed, correct, corrected, correction, actually, instead, spelling, spelled, spelt, badlo, badal`.

- [ ] **Step 1: Write the failing tests** in `tests/test_skill.py`. Use the file's `session`, `store`, `hb`, `with_worker`, `reading`, `request` and `item` helpers.

```python
RENAME = reading(request("rename", item("chilli", place="fridge"), target="green chilli"))

def test_a_rename_is_read_back_and_undone(session, store, hb):
    cid = hb.add_item("Chilli", 1, "fridge")
    turn, _ = with_worker(store, RENAME, lambda: session.answer("change the chilli in the fridge to green chilli"))
    assert turn.speech == "Renamed the chilli in the refrigerator to green chilli. Anything else?"
    turn = session.answer("undo that")
    assert turn.speech == "Undone. The green chilli is called chilli again. Anything else?"
    assert hb.item_map[cid].name == "Chilli"

def test_a_rename_without_a_renaming_word_is_not_acted_on(session, store, hb):
    cid = hb.add_item("Chilli", 1, "fridge")
    turn, _ = with_worker(store, RENAME, lambda: session.answer("I bought green chilli"))
    assert turn.speech == UNCLEAR
    assert hb.item_map[cid].name == "Chilli" and hb.writes == []

def test_a_rename_in_two_places_asks_which(session, store, hb):
    hb.add_item("Chilli", 1, "fridge"); rack = hb.add_item("Chilli", 1, "rack")
    rename = reading(request("rename", item("chilli"), target="green chilli"))
    turn, _ = with_worker(store, rename, lambda: session.answer("rename chilli to green chilli"))
    assert turn.speech == "The chilli in the refrigerator or the kitchen rack?"
    turn, _ = with_worker(store, reading(answer="the kitchen rack"), lambda: session.answer("the kitchen rack"))
    assert turn.speech == "Renamed the chilli in the kitchen rack to green chilli. Anything else?"
    assert hb.item_map[rack].name == "Green chilli"

def test_a_rename_while_a_question_waits_is_told_to_wait(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    with_worker(store, reading(request("add", item("butter", 1))), lambda: session.answer("I bought butter"))
    turn, _ = with_worker(store, RENAME, lambda: session.answer("change the chilli to green chilli"))
    assert turn.speech == "Let's finish this first. Where are you keeping the butter?"
    assert not any(w[0] == "rename_item" for w in hb.writes)

def test_a_rename_and_an_add_in_one_sentence_both_run(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    both = reading(request("rename", item("chilli"), target="green chilli"),
                   request("add", item("onion", 1, place="kitchen rack")))
    turn, _ = with_worker(store, both, lambda: session.answer("change chilli to green chilli and I bought an onion for the rack"))
    assert turn.speech.startswith("Renamed the chilli in the refrigerator to green chilli. Saved 1 onion")
    assert turn.speech.endswith("What else did you buy?")

def test_homebox_down_while_reading_a_rename_says_not_saved(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    thread, _ = worker_replies(store, RENAME, before_publish=lambda: setattr(hb, "fail", True))
    turn = session.answer("change the chilli to green chilli")
    thread.join(3)
    assert turn.speech == f"{UNREACHABLE} {NOT_SAVED}"

def test_a_rename_with_a_no_runs_once_the_question_is_dropped(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    with_worker(store, reading(request("add", item("butter", 1))), lambda: session.answer("I bought butter"))
    no_and_rename = reading(request("rename", item("chilli"), target="green chilli"), answer="no")
    turn, _ = with_worker(store, no_and_rename, lambda: session.answer("no, but change the chilli to green chilli"))
    assert turn.speech == ("Okay, I've left that out. "
                           "Renamed the chilli in the refrigerator to green chilli. Anything else?")

def test_a_rename_question_left_unanswered_is_noted():
    q = {"type": "which_item", "kind": "rename", "items": [], "prompt": "The chilli in …?", "options": [], "subject": "0"}
    note = _unsaved_note({SAID: "rename chilli to green chilli", QUESTION: q})
    assert note is not None and note["question"] == q
```

(Homebox fails only after the job is submitted, because `submit` reads the place names first. That's the same way as `test_homebox_down_while_reading_the_places_said_says_not_saved`. Split the lines compressed with `;` when you write these tests. They are compressed here only to save space, and ruff's line length is 100.)

In `tests/test_wording.py`: `intents_of` of a reading whose only request is a rename, with `said="I bought green chilli"`, is `[]`. With `said="rename chilli to green chilli"` it is `["rename"]`.

- [ ] **Step 2: Run them and watch them fail**

Run: `.venv/bin/python -m pytest tests/test_skill.py tests/test_wording.py -q -k "rename"`
Expected: FAIL. The rename is read as `other` ("Sorry, I can only keep track…"), and the note test fails because kind `rename` isn't noted.

- [ ] **Step 3: Implement.**
  - `_requests` drops a rename when `not _asks_rename(said)`, as it does for undo.
  - `run` gets a `rename` branch:
    - no items gives `NO_ITEMS_LINE`;
    - no target gives `CAUGHT_NOTHING`;
    - it starts the undo record the way add and use do (`STARTED`);
    - it builds `p = _items(request)[0]`, sets `p.new_name = target`, and calls `outcome = self.engine.rename(p)`;
    - `follow = follow or ANYTHING_ELSE`.
  - `_writes` counts `rename`.
  - `_EXTRA_INTENTS` gains `rename`, and the `finish_first` loop treats it like add and use.
  - `resolved` sets `STARTED` for kind `rename` too.
  - `_unsaved_note` keeps a question of kind `rename`.

- [ ] **Step 4: Run the tests and watch them pass, then run the whole suite and lint**

Run: `.venv/bin/python -m pytest -q && .venv/bin/python -m ruff check src tests && .venv/bin/python -m ruff format --check src tests`
Expected: all pass, and ruff is clean.

- [ ] **Step 5: Commit**

```bash
git add src/homebox_alexa/skill.py tests/test_skill.py tests/test_wording.py
git commit -m "Run a rename the model reads, only when the sentence asks for one"
```

### Task 5: Docs

**Files:**
- Modify: `CLAUDE.md` (homebox-alexa):
  - the reading's intent list gains rename;
  - a bullet under "The Inventory Rules" for renaming (clash, which-one, undo);
  - the Homebox section's PUT bullet: PUT is now also sent to rename, always after reading the item whole;
  - the guard words next to undo's;
  - the `rename@old>new` wording token.
- Modify: `deploy/DEPLOY.md`:
  - a new `### 11.16 Renaming` with this conversation and checks;
  - step 8: the check has 71 lines now, and the five rename lines have no baseline until measured;
  - the clean-up list: rename back anything renamed.

```text
You:   I put the chilli in the fridge
Alexa: Saved 1 chilli, in the refrigerator. What else did you buy?
You:   change the chilli in the fridge to green chilli
Alexa: Renamed the chilli in the refrigerator to green chilli. Anything else?
You:   undo that
Alexa: Undone. The green chilli is called chilli again. Anything else?
```

  - [ ] In the web UI, the renamed item keeps its notes, price and unit.
  - [ ] "I bought green chilli" after this is an add, never a rename.
- Modify: `docs/superpowers/specs/2026-12-19-home-box-rename-design.md`: Status → approved (2026-12-19).

- [ ] **Step 1:** Make the edits above, then run the suite one last time. Run: `.venv/bin/python -m pytest -q`. Expected: all pass.
- [ ] **Step 2: Commit**

```bash
git add CLAUDE.md deploy/DEPLOY.md ../docs/superpowers/specs/2026-12-19-home-box-rename-design.md
git commit -m "Document renaming an item"
```

## After the Tasks: the Gate

1. Run the leak grep on every unpushed commit. Then hand over `! git push`.
2. On the GL752VW: `git pull && docker compose up -d --build`, then the wording check (DEPLOY.md step 8).
3. **The rename stays** only if every line that passed at 60/66 still passes. If any did not, revert Task 3's commit (`git revert`, never a history rewrite) and plan approach B: fixed wordings matched in code.
4. If a rename line is missed but nothing else got worse, read the printed reading. If the roles were swapped or the rename wasn't seen, add one rename example to the prompt, and keep it only if the next run is no worse.
5. Then 11.16 on the Echo.
