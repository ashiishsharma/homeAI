# homebox-alexa

**Home Box AI integration**, an Alexa skill invoked as **"home box"**. It keeps a voice-run inventory of everything stored in the house (groceries, tools, clothes, jewellery) in a self-hosted [Homebox](../homebox/README.md).

```
You:   Alexa, open home box.
Alexa: Home Box here. What did you put away, use up, or want to find?
You:   I bought two packets of milk and six eggs.
Alexa: Where are you keeping the milk and eggs?
You:   The fridge.
Alexa: Saved 2 packets of milk and 6 eggs, in the refrigerator. What else did you buy?
You:   That's all.
Alexa: Saved 2 items. Bye.
```

It does five things, however they're worded:

- adding ("I bought …", "kept two packets of milk in fridge");
- using up ("I finished the milk", "I used two eggs");
- setting a count, whatever was recorded ("I have 39 eggs now", "update the eggs count to 39");
- listing a place ("what's in the fridge", "what all I have in my kitchen");
- finding ("where is the drill", "do we have any atta left").

One sentence can ask for more than one ("I finished the milk and bought two new packets"). Everything saved is read back. "Undo that" takes back the last sentence, all of it. Items that run out stay in Homebox at quantity 0, so Home Box AI integration can say where they were.

**Everything said is read by a language model**, except a few control words (stop, continue, yes, no, undo, that's all, help), through the FreeLLMAPI on the M1 Pro. The model is told what was just asked, so a free-worded answer ("in the fridge I think") works too. By default that's a local Ollama model, but `LLM_MODEL` can name any engine FreeLLMAPI offers, including cloud ones, and FreeLLMAPI may fall back to one. The inventory rules themselves (duplicates, units, places, questions, undo) are code, and Homebox is only ever written by the api.

## How It Runs

API, worker and Redis run under Docker Compose on the GL752VW, next to Homebox (`../homebox/`). The worker calls the M1 Pro's FreeLLMAPI over the LAN (`../mac-llm/`). The machine's existing cloudflared tunnel exposes only `/alexa/<ENDPOINT_TOKEN>`.

- **`CLAUDE.md`**: the design, the constraints and why they're there.
- **`deploy/DEPLOY.md`**: the full runbook, in order.

In short:

```bash
cp .env.example .env && $EDITOR .env     # SKILL_ID, ENDPOINT_TOKEN, LLM_*, HOMEBOX_API_KEY
docker compose up -d --build
curl -s localhost:8082/health
```

Then paste `alexa/interaction-model.json` into the Alexa console and **Build Model**, for each locale, before pointing the endpoint at `https://homebox.example.com/alexa/<ENDPOINT_TOKEN>`.

## Testing the Pipeline From the LAN

`POST /parse/<ENDPOINT_TOKEN>` sends a sentence through the same queue and worker and returns the reading the model made of it, which engine read it, and how long it took. `asked` is optional: what the assistant had just asked, as a turn would send it. It **never writes to Homebox**.

```bash
curl -s http://<gl752vw-lan-address>:8082/parse/<ENDPOINT_TOKEN> \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "I finished the milk and bought two new packets", "asked": "Anything else?"}'
```

| Status | Body |
|---|---|
| 200 | `{"ok", "reading", "routed_via", "reason", "model_seconds", "seconds"}`, where `reading` is `{"answer", "places", "requests"}` |
| 422 | `utterance` missing or empty, or `asked` not a string |
| 504 | `{"detail": "timed out waiting for the model"}`, after `LAN_WAIT_S` |
| 404 | wrong or missing token |

To compare engines, change `LLM_MODEL` in `.env`, run `docker compose up -d`, and send the same sentence again.

**The wording check** runs the sample sentences in `deploy/wording.txt` through `/parse` and reports any the model reads differently from what's expected. Run it after any model or prompt change:

```bash
docker compose exec -T api python -m homebox_alexa.wording < deploy/wording.txt
```

## Development

```bash
python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests
```

The tests are hermetic: a fake Homebox, `fakeredis` and `respx` stand in for everything on the network.
