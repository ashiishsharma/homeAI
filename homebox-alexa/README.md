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

It does four things:

- adding ("I bought …", "I put … in …");
- using up ("I finished the milk", "I used two eggs");
- listing a place ("what's in the fridge");
- finding ("where is the drill", "how much rice is left").

Everything saved is read back. "Undo that" takes back the last sentence. Items that run out stay in Homebox at quantity 0, so Home Box AI integration can say where they were.

**Add and use-up sentences are read by a language model**, through the FreeLLMAPI on the M1 Pro. By default that's a local Ollama model, but `LLM_MODEL` can name any engine FreeLLMAPI offers, including cloud ones, and FreeLLMAPI may fall back to one. Listing, finding and undo never touch the model, so they keep working when it's down.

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

`POST /parse/<ENDPOINT_TOKEN>` sends a sentence through the same queue and worker and returns the structured items, which engine read it, and how long it took. It **never writes to Homebox**.

```bash
curl -s http://<gl752vw-lan-address>:8082/parse/<ENDPOINT_TOKEN> \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "I used two eggs", "kind": "remove"}'
```

| Status | Body |
|---|---|
| 200 | `{"ok", "items", "routed_via", "reason", "model_seconds", "seconds"}` |
| 422 | `utterance` missing or empty, or an unknown `kind` (`add`, `remove`, `remove_all`) |
| 504 | `{"detail": "timed out waiting for the model"}`, after `LAN_WAIT_S` |
| 404 | wrong or missing token |

To compare engines, change `LLM_MODEL` in `.env`, run `docker compose up -d`, and send the same sentence again.

## Development

```bash
python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests
```

The tests are hermetic: a fake Homebox, `fakeredis` and `respx` stand in for everything on the network.
