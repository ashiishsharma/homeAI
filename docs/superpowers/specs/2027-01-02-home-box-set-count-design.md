# Home Box: setting a count, and two fixes from the eggs conversation

Approved 2027-01-02 ("go ahead with all three fixes"). Amends `2026-12-12-home-box-design.md` and `2026-12-18-home-box-free-wording-design.md`.

## Why

On 2027-01-02 the user tried to correct the eggs count by voice, from 11 to 39. Home Box can only add to a count or take from it, so each sentence that said "the count is 39" was saved as 39 more eggs: 50, 89, 128, then 167. Then "used up one twenty eight eggs" emptied the eggs. The conversation is in the session of that date.

Three things went wrong:

1. **There's no way to say what the count is now.** "update the total eggs count in kitchen refrigerator to thirty nine" could only be read as an add.
2. **"count" isn't a known word for a plain number.** The model gave the unit "count", and Home Box asked "You count eggs one by one. How many is a count?".
3. **The all-gone flag beat the number said.** "used up one twenty eight eggs" came back as "There's no eggs left". That wording is only spoken when the whole amount was taken, so the model set `all`, and `all` ignores the quantity (`engine.py`, `_write_removals`).

## What changes

### 1. A new request: `set`

- **Read by the model.** A new intent, `set`: they say how many or how much of something there is now, or ask to change, correct or update its count to a number. The item's `quantity` is the new total. It's one line in the prompt's intent list, with no new example, because qwen2.5:7b is easily swayed by examples.
- **Applied by the engine** (`Engine.set_count`), with the same rules as using up:
  - The item is found by name, narrowed by the place said. Several matches get the which-one question.
  - The unit is the stored one when none is said. Grams and kilos, and ml and litres, convert; any other unit is a clash, asked about as for an add.
  - With no number ("update the eggs count"), it asks "How many eggs do you have now?". That reuses the how-much question, so a worded answer ("thirty nine") works without the model.
  - It writes the quantity with `PATCH` and keeps the old value in the undo record, so "undo" puts it back.
  - The read-back is the same as after an add, "You now have 39 eggs, in the refrigerator.", or "There's no eggs left." for 0.
- **An item that isn't recorded** is added instead, as if they'd said they put it away. That includes asking where it's kept. This applies only when none of the request's items is recorded; otherwise an unknown one is read back as "I don't have any … recorded.", as for using up.
- **The skill** treats `set` like add and use wherever a request writes: the undo record, "Let's finish this first" while a question waits, a session-end note, and an answer's extra requests. After a set, the follow-up question is "Anything else?".
- **Help** gains one sentence: "Or how many you have now, like: I have 30 eggs."

### 2. "count" is a plain number

`units.py` adds "count" and "counts" to the words for a plain count, beside "nos" and "number".

### 3. A number said beats "all gone"

When the model sets `all` and also gives a quantity, the quantity is taken off, as for any stated amount. So "used up 128 eggs" out of 167 leaves 39. A quantity of all there is, or more, still leaves none. "I finished the milk", with no number, still empties it.

**Risk:** if the model gave a quantity of 1 for "I finished the milk" with no number said, this would take 1 instead of emptying it. The prompt already says quantity is null when no amount is said, and the wording check doesn't score quantities. Watch the read-backs after deploying.

## The gate

`set` changes the prompt and the schema, so it has to pass the wording check (`deploy/DEPLOY.md` step 8). New `set` lines are added to `deploy/wording.txt`, taken from the real conversation. **It stays only if every line that passed before still passes**, on the same household. If that fails, take the prompt line back, leaving fixes 2 and 3 and the engine code in place.

## Not in scope

- Treating "no, the count is 39" after a read-back as "undo, then set". With `set`, that sentence now sets 39, which is the right result, and "undo" on its own still takes back the last sentence.
- Setting a count through a one-shot ("Alexa, ask home box …") beyond what the existing openings already send to the model.
