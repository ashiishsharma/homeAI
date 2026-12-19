# Home Box AI integration: say it your own way

Status: approved by the user, 2026-12-18. It amends the stage-1 design, `2026-12-12-home-box-design.md` ("the stage-1 spec"). Where the two disagree, this one wins. Everything it doesn't mention stays as the stage-1 spec says.

## Why

Home Box AI integration decides what a sentence means from fixed lists of opening words. "I bought …" means adding, "what's in …" means listing, and so on. Any sentence whose opening words aren't on a list is misread. The first real one was "what all I have in my kitchen": it was taken as an item to find. The user speaks Indian English ("what all", no "do", "almirah"), and no list will ever cover the ways they actually talk.

The user's priority (2026-12-18) is **freedom in how they word their queries and the conversation**. Questions about the inventory ("what's running low?") are a later stage.

## Goals, non-goals, anti-goals

**Goals:**
- Any reasonable wording of the four stories works inside a session: adding, using up, listing a place and finding an item. That includes Indian English and sentences without opening words.
- Answers to Home Box AI integration's own follow-up questions can be worded freely too ("in the fridge, I think", "the bedroom one", "about half a kilo", "milk in the fridge and eggs in the pantry").
- One sentence can carry more than one request ("I finished the milk and bought two new packets").
- A new phrasing never needs a code change.

**Non-goals (this stage):**
- Questions answered from the inventory ("what's running low?", "can I make an omelette?"). That is option C, a later stage.
- The model writing its own replies. Every reply is still composed by Home Box AI integration.
- Answers that point at another item ("keep it with the eggs"). Home Box AI integration would have to tell the model where every item is kept, which belongs with option C. *(My call, after the builder check.)*
- Working while the M1 is off. The M1 is a permanent part of the system (user, 2026-12-18).
- Performance tuning. The M1's model is fast in practice (user, 2026-12-18).

**Anti-goals (a failure even if it works):**
- **A silent wrong save.** The model now decides whether a sentence is an add at all, so a question misread as an add would write something. Every save is still read back, and undo still takes it back.
- **A lost request.** A new sentence still never replaces one that is pending.
- **The model writing to Homebox, or creating a place, on its own.** It still only reads.
- **A list of phrasings to maintain.** Apart from the one-shot samples already in the interaction model, which stay unchanged (below), no wording lives in code.

## Approaches

Three were considered (2026-12-18):

- **A. The model as a fallback.** The opening-word lists stay, and only sentences they don't recognise go to the model. It's the smallest change, but the lists stay, and so does the split between two ways of understanding.
- **B. The model reads every sentence.** ← **chosen by the user.** One way of understanding everything. The cost is one model call per turn, which the user accepts because the M1 is always on and fast.
- **C. The model as an assistant over the inventory.** It answers questions from the inventory in its own words, and proposes writes for Home Box AI integration to apply. It's deferred: the user put wording freedom first. B is built so that C can be added later as one more kind of request.

## The design

### What goes to the model

**Everything the user says goes to the model, except a short set of control words**, matched exactly against the whole utterance:

- stop, cancel, exit, bye, never mind;
- continue, go on, carry on (they collect the model's answer, so they can't wait for it);
- yes and no (also Alexa's built-in Yes and No intents);
- undo, undo that, that's wrong;
- that's all, done, nothing else;
- help.

These keep today's behaviour exactly. Worded any other way ("forget what I just said", "I'm good for now", "what can you do?"), the same requests go to the model, which recognises them.

**Every sentence is sent with what Home Box AI integration last asked**, so the model reads it in context:
- "A kilo of rice" after "What else did you buy?" is an add.
- "The fridge" after "Where are you keeping the milk?" is an answer.
- "The bedroom one" after "The bedroom almirah or the guest room almirah?" is a choice.

This replaces today's `awaiting` rule (the next sentence after an add is an add).

**The prompt also carries the household's item names** (names only, no quantities), after the place names. That lets the model map "dahi" to an existing "Curd", or "the fridge" to "Refrigerator", when it is clearly the same thing under another name. Saying "I bought dahi" then raises Curd's count instead of making a duplicate, and the read-back says "Curd". The prompt tells the model to use an existing name only when it is the same thing, never for something merely similar ("drill bits" is not "Drill"). The instructions come first and the item names last, so Ollama's cached prefix survives most changes to the inventory.

### What the model returns

One JSON shape for every sentence, requested with a strict JSON schema and checked again by Home Box AI integration, as today:

- `answer`: when the sentence answers the question Home Box AI integration asked, the answer in plain words Home Box AI integration's existing rules can read. That's a place name, one of the offered options, a number or an amount, or yes or no. For "Where are you keeping …?" about several items, it can give **a place per item**. Otherwise it's empty.
- `requests`: what the sentence asks for, in the order said. Each request has:
  - an `intent`: add, use, list, find, undo, done, help, or other;
  - for add and use, the `items`, exactly as today: name, quantity, unit, place, category, and `all` ("finished", "gave away");
  - for list and find, the `target`: the place or item words.

Off-topic sentences ("what's the weather?") come back as `other`. Home Box AI integration then says what it can help with. A reply that fails the schema is "I couldn't work that out just now", as today.

### What Home Box AI integration does with it

**The engine is unchanged in what it decides.** Matching places, finding duplicates, converting units, which question to ask, what to write, and every read-back stay exactly as they are. Only how a sentence reaches the engine changes.

- **An answer** goes to the engine's existing answer handling, as if the person had said it in those words. If it doesn't fit (for example, a choice that isn't one of the options), the question is asked again, as today.
- **A place per item.** "Milk in the fridge, eggs in the pantry" puts each item in its own place. An item the answer doesn't place is asked about again.
- **A reply that restates the waiting request is an answer, not a new add.** "Put the two packets in the fridge" fills in the place, and the amounts already read stay as they were. The prompt tells the model never to repeat the waiting items as requests. As a guard, Home Box AI integration also ignores an add or use request for an item that is waiting on the question, so nothing is saved twice.
- **Anything new in the same reply** ("the fridge, and I also got bread") is handled once the waiting request is done, like a second request in one sentence.
- **Add and use requests** go to the engine's add and remove handling, as today.
- **List and find requests** go to the engine's listing and finding, as today. If a question is waiting, it's asked again afterwards, as today.
- **Undo, done and help** behave like their control words.
- **A new add or use while a question is waiting** gets "Let's finish this one first", followed by the question. One question waits at a time, as today.

### Several requests in one sentence

The requests are handled in the order said:
- Each add or use request is resolved, saved and read back before the next one starts. The read-backs are joined into one reply.
- If one asks a question, the remaining requests wait in the session until it is answered.
- **Undo covers everything the sentence saved.**
- An add that names no place still asks where, as today. "I finished the milk and bought two new packets" asks where the new milk goes.

This changes one stage-1 property. Today a sentence abandoned halfway through its questions saves nothing. Now that holds **per request**: an earlier request in the same sentence may already be saved and read back. If the person walks away with a later request unsaved, the next launch names what wasn't saved, not the whole sentence.

### One-shot invocations: kept as they are

The user chose (2026-12-18) to **keep today's one-shots as they are**. Widening them is out of scope for this stage. **The interaction model doesn't change**, so nothing has to be pasted into the Alexa console for this stage.

- **Today's one-shots keep working.** The five content intents (Add, Use, UseUp, ListPlace, Find) and their samples stay. Their handlers put a fixed opening back in front of the slot text ("I bought …", "I used …", "I finished …", "what's in …", "where is …"). They then send that sentence to the model like any other.
- **A one-shot Alexa can't match still fails**, as today. Opening Home Box AI integration first ("Alexa, open home box") and then speaking always works.
- **Inside a session nothing changes on Alexa's side.** Every turn already elicits `AnswerIntent.text` and receives the whole sentence. When Alexa matches a content intent mid-session instead, its sentence is rebuilt the same way.

The opening-word lists in `openers.py` aren't needed to understand sentences any more. The interaction model is now the only place those samples live.

### The turn

The queue, the single worker, `FIRST_WAIT_S`, `FOLLOWUP_WAIT_S`, "say continue" and `JOB_BUDGET_S` all stay. What changes:
- **"One moment" is spoken only when the model is slow.** Every turn now waits on the model, and a filler before a 1-second answer is noise. Home Box AI integration first waits a short time (about 1.5 s, a setting). Only if the answer hasn't arrived by then does it send the progressive "One moment".
- **"I'm still working on your last one. Say continue first" now applies to every sentence**, not just adds and uses, because listing and finding also go through the queue. With a fast model this is rare.
- **Nothing answers without the model any more**, except the control words. The stage-1 line "listing and finding never touch the model" is withdrawn.

### Testing the wording

- **`/parse/{token}`** returns the model's whole reading (answer and requests), takes an optional question for context, and still never writes to Homebox.
- **A wording check:** a file of sentences, each with what it should mean, and a script that runs them through `/parse` against the real model and prints any read differently. It ships with at least 40 sentences, including the user's Indian-English phrasings, answers to each kind of follow-up question, and sentences with two requests. It's how a model or prompt change is judged before deploying.

### What leaves the house

Every sentence, the place names and the item names now go to the model on every turn. When `LLM_MODEL` names a cloud engine, or FreeLLMAPI falls back to one, they go to that provider. The user accepted cloud routing with no guards in stage 1 (2026-12-12) and isn't concerned about it, so no guard is added. The skill's description in `alexa/skill-manifest.example.json`, which says "Finding and listing never leave the house", is corrected to say that every sentence and the item names may go to a cloud provider.

## What stays as it is

The engine and every rule in it, read-backs, undo, places created only on a yes, the "no duplicates" rule, units, quantity 0 for run-out items, the walk-away note (with the per-request change above), Redis, the security gates, the deployment, and `LLM_MODEL` as the switch.

## Stage-1 lines this replaces

| Stage-1 spec | Now |
|---|---|
| Alexa recognises the action, a model reads the details (approach C there) | The model reads the whole sentence, action included |
| The opening-words table under "The conversation" | Control words only; everything else goes to the model |
| "Only add and use-up sentences are sent. Listing and finding never touch the model" | Every sentence is sent, except control words |
| "What stays synchronous: listing, finding, undo, yes/no answers and the follow-up questions" | Only the control words stay synchronous |
| A sentence abandoned halfway through its questions saves nothing | That holds per request within a sentence |
| The model is told the place names | Place names and item names |
| The skill description: "Finding and listing never leave the house" | Every sentence and the item names may go to a cloud provider |

## Verification

- **Hermetic unit tests**, as today, with a fake worker returning readings:
  - each intent routed to the right engine call;
  - an answer, and a reading that isn't the answer (a find while a question waits);
  - a place per item, a restated request taken as the answer with nothing saved twice, and a new request in the same reply handled afterwards;
  - two requests in one sentence, including one that asks a question, and undo afterwards;
  - control words handled without a job;
  - "say continue first" for a list while a job is pending;
  - the item names and the last question carried in the job;
  - "One moment" sent only when slow;
  - a one-shot through each content intent reaches the model with its opening put back.
- **The wording check** against the local model on the M1, all sentences read as expected, before deploying.
- **On the Echo Dot:** the user's own phrasings for each story, a free-worded answer to each kind of question, a two-request sentence followed by "undo that", and one of today's one-shots, to confirm it still works.

## Left to the builder

- The prompt text and its examples.
- The schema's field names.
- How the waiting requests and the last question are kept in the session (small, as today).
- The progressive-response delay.
- The wording-check file's format.
- What "other" and "let's finish this one first" say.
