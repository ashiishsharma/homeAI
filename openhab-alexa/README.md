# openhab-alexa

**Home Switch**, an Alexa skill invoked as **"home switch"**. It turns the household's openHAB switches on and off, and says whether one is on, talking to openHAB's REST API directly on the GL752VW. No cloud is in the path, neither myopenhab.org nor the self-hosted openHAB Cloud.

```
You:   Alexa, ask home switch to turn on the geyser.
Alexa: Turned on Home Geyser.

You:   Alexa, ask home switch if the driveway light is on.
Alexa: Drive Way Light is off.

You:   Alexa, open home switch.
Alexa: Home Switch here. I can switch Home Geyser and Drive Way Light,
       or tell you if one is on. What would you like?
```

The devices come from openHAB: every `Switch` item with `alexa` metadata, under the name in that metadata. Tag another item in openHAB and it's switchable here, with no code change. Add its name to the `DEVICE` slot type in the interaction model too, so Alexa hears it well.

## How It Runs

One container under Docker Compose on the GL752VW, next to openHAB. The machine's existing cloudflared tunnel exposes only `/alexa/<ENDPOINT_TOKEN>`.

- **`CLAUDE.md`**: the design, the constraints and why they're there.
- **`deploy/DEPLOY.md`**: the full runbook, in order.

In short:

```bash
cp .env.example .env && $EDITOR .env     # SKILL_ID, ENDPOINT_TOKEN, OPENHAB_TOKEN
docker compose up -d --build
curl -s localhost:8083/health            # {"status":"ok","openhab":true,"devices":2}
```

Then paste `alexa/interaction-model.json` into the Alexa console's English (IN) locale and **Build Model** (with *Sync locales* on, it's copied to English (US); see `deploy/DEPLOY.md` step 6), and point the endpoint at `https://homeswitch.example.com/alexa/<ENDPOINT_TOKEN>`.

## Development

```bash
python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests
```

The tests are hermetic: `respx` stands in for openHAB, and Alexa envelopes go through the real ask-sdk dispatch.
