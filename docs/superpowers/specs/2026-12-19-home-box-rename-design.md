# Home Box AI integration: renaming a stored item by voice

Status: approved (2026-12-19). This amends `2026-12-12-home-box-design.md` and `2026-12-18-home-box-free-wording-design.md`. It is a small change: one new kind of request.

## Why

An item gets saved under a name that later needs correcting or making more precise. For example, "chilli" was saved in the kitchen refrigerator and should be "green chilli". Today that can only be fixed in the Homebox web UI.

## What it does

```
You:   change the chilli in the fridge to green chilli
Alexa: Renamed the chilli in the refrigerator to green chilli. Anything else?
```

- Only the name changes. Quantity, unit, place, category, notes, prices and photos stay exactly as they were.
- **Which item:**
  - The old name is matched the same way as for using up and finding.
  - A place said with it ("the chilli in the fridge") narrows the match.
  - If several items still match, it asks which one, as using up does: "The chilli in the refrigerator or the chilli in the kitchen rack?"
  - If none match: "I don't have any chilli recorded."
  - A run-out item (quantity 0) can be renamed too.
- **The new name is kept as said** ("green chilli"). It is stored with a capital first letter, like a new item.
- **"Undo that"** puts the old name back.
- **While another question waits**, a rename is told "Let's finish this first.", like an add or a use. After a "no", it runs.

## Decisions

| Decision | Made by |
|---|---|
| Renaming covers stored items. The use case is correcting or refining a name after saving. | you |
| **Approach A: the model reads a rename.** The reading gets a new request kind, `rename`. Its `items` hold the item as stored, with a place if one was said, and its `target` is the new name. Any wording works. | you |
| **The prompt change is gated on the wording check.** New rename lines are added to `deploy/wording.txt`. The change stays only if every line that passed before (60/66) still passes. If the model gets worse, the fallback is approach B (fixed wordings matched in code), not further prompt tuning. | you |
| **The prompt gets one line of description and no example**, because qwen2.5:7b is easily swayed by examples. An example is added only if the check shows rename lines missed, and that example is gated on the check too. | my call |
| **A rename counts only if the sentence has a renaming word**: rename, name, naam, call, change, correct, actually, instead, spelling, and similar. This is the same guard undo has, so a misread add can't rename anything. | my call |
| **A rename onto a name already used in the same place changes nothing.** Alexa says "You already have green chilli in the refrigerator, so I've left the chilli as it is." The same name in a different place is fine, because those are separate items anyway. | my call |
| **How the write is done:** Homebox's PATCH can't change a name, and its PUT clears every field it isn't sent. So the item is read in full (`GET /entities/{id}`) and written back with only the name changed. The mapping is: tags to `tagIds`, parent to `parentId`, entity type to `entityTypeId`, and custom fields (the Unit included), notes, prices, purchase, warranty and sold details carried over as they are. Attachments aren't part of the PUT and are left alone. Tests pin that every field survives. Undo uses the same write. | my call, forced by the API |

## Goals, non-goals, anti-goals

- **Goal:** rename an item by voice in a session, in any reasonable wording, with a read-back.
- **Non-goals:**
  - renaming places, which stays in the web UI;
  - a one-shot "Alexa, ask home box to rename …", because the interaction model's samples stay frozen;
  - merging two items.
- **Anti-goals:**
  - a rename that wipes anything set in the web UI;
  - a sentence that wasn't a rename renaming something;
  - a rename that leaves two items with the same name in one place;
  - a rename that isn't read back.

## Left to the builder

- The exact list of renaming words.
- The prompt line's wording.
- The new wording-check lines (at least four, in different wordings, including one with a place).
- How the which-one question carries the new name between turns.
- What is said when the new name equals the old one.
