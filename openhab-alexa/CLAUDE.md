# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Ignore `.idea/` and its contents entirely.

## What This Is

**Home Switch**, an Alexa custom skill invoked as **"home switch"**. It turns openHAB `Switch` items on and off and says whether one is on, by calling openHAB's REST API directly on the GL752VW. The design is `../docs/superpowers/specs/2026-12-28-home-switch-design.md`.

It exists because Amazon's official openHAB skill reaches openHAB only through myopenhab.org, and this openHAB's cloud connector points at a self-hosted openHAB Cloud instead (for push notifications). The connector can attach to one cloud only. **Nothing here may route through either cloud**: that coupling is what broke Alexa before.

It shares nothing with `../homebox-alexa/`, `../llm/` or `../advanced-home-ai/`. Its skeleton (the two gates in `main.py`, `config.py`'s Alexa settings, the test envelopes) was **copied** from homebox-alexa and is owned here now. Never import across projects. It has no model, no Redis and no worker: a switch needs no interpretation, and its two REST calls fit Alexa's ~8 s.

## Commands

```bash
python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # setup
.venv/bin/python -m pytest -q                                    # all tests
.venv/bin/python -m pytest tests/test_skill.py -q                # one file
.venv/bin/python -m ruff check --fix src tests                   # lint
.venv/bin/python -m ruff format src tests                        # format

docker compose up -d --build      # needs .env; see deploy/DEPLOY.md
curl -s localhost:8083/health     # {"status":"ok","openhab":true,"devices":2}
```

The tests are hermetic. `tests/fakes.py` holds openHAB's items as the REST API returns them, `respx` stands in for openHAB (the `openhab_mock` fixture, with routes named `items` and `command`), and `tests/envelopes.py` dispatches real Alexa envelopes through ask-sdk.

`docker compose config` fails without a `.env`. That's deliberate: starting without `SKILL_ID` and `ENDPOINT_TOKEN` would leave the geyser switchable by a stranger.

## Where the Code Lives

- `main.py`: the routes and the two gates, plus `/health`.
- `skill.py`: the handlers, every spoken line, and slot reading (entity-resolution value first, then the raw words).
- `devices.py`: matching a phrase to a device.
- `openhab.py`: the REST client and `Device`.
- `config.py`: the single cached `Settings`.

## Behaviour Worth Preserving

- **Devices are read from openHAB on every request** (`GET /rest/items?metadata=alexa`): a `Switch` item with `alexa` metadata. Nothing about the household's devices lives in code. The spoken name is the metadata's `config.name`, then the item `label`, then the item `name`. The order matters: this household's labels are bare item names (`ESP32HomeGeyserSwitch`), and the names Alexa used are in `config.name`.
- The same list carries each state, so **status is one call** and **a switch is two** (list, then `POST /rest/items/{item}` with `ON` or `OFF` as `text/plain`).
- **The command is sent even when openHAB already shows that state.** The state can be stale, and `ON` to a relay that's on changes nothing. The answer is then "… was already on."
- **`NULL`/`UNDEF` is never said as off**: "openHAB doesn't know whether … is on right now."
- **One-shots end the session.** A turn that can't act (no device said, unknown, ambiguous) asks and listens once for a whole new request. Launch and help list the devices and listen.
- **Matching** (`devices.find`): lowercase, punctuation and one leading article dropped, spaces removed on both sides, so "driveway light" is "Drive Way Light". Exact matches beat partial ones; a partial match ("geyser" in "Home Geyser") needs at least 3 letters. Two matches get "Did you mean A or B?".
- **Every openHAB failure** (connect, timeout, non-2xx, bad JSON) is one exception, `OpenHABUnavailable`, spoken as "I can't reach openHAB right now." Its message names the status or exception class, never the token.
- Every request sends `Accept: */*`: openHAB 5.1 answers 400 to some combined Accept headers (`../openHAB/README.md`).
- Device names are escaped for SSML before they're spoken.

## What Runs Where

This compose project (`openhab-alexa`) owns exactly one service, `api`, with no `container_name:` and no named network. It publishes host port **8083** (openHAB holds 8080 and Home Box 8082), 8080 inside the container.

- **openHAB** is its own compose project on the GL752VW. The api reaches it through the host, at `http://host.docker.internal:8080` (`extra_hosts: host-gateway`). With ufw active, this project's subnet may need a rule to reach 8080 (`deploy/DEPLOY.md` step 5).
- **cloudflared** is the GL752VW's existing tunnel. It probably runs from a token, which makes it dashboard-managed: the hostname and path rule are set there, and `deploy/cloudflared-ingress.yml` describes the same rule for a `config.yml`-managed tunnel.

## Security Posture

- The tunnel exposes only `/alexa/<token>`, through a hostname of its own. `/health` and openHAB are never routed.
- Every Alexa request passes two gates, **cheapest first**. First the `ENDPOINT_TOKEN` path secret, compared with `secrets.compare_digest`, where a rejection is a **404** rather than a 401. Then Amazon's signature and timestamp verification (`WebserviceSkillHandler`) and `SKILL_ID` (set on the `SkillBuilder`). `VERIFY_REQUESTS=false` is for offline tests only. `tests/test_endpoint.py` and `test_skill_id_rejects_another_skills_envelope` pin this.
- uvicorn runs with **`--no-access-log`**, because the access log would write the token to disk on every request. Rotate tokens with `docker compose up -d`, **not `restart`**, which keeps the old environment.
- `OPENHAB_TOKEN` is an openHAB API token made for this skill alone, so it can be revoked on its own. It and `ENDPOINT_TOKEN` live only in the GL752VW's `.env`, which is gitignored.
- The repo is public: real hostnames, IPs, tunnel names, tokens and skill IDs stay out of tracked files. Examples use `homeswitch.example.com`.

## Alexa Interaction Model

`alexa/interaction-model.json` must be pasted into the developer console. No code here deploys it. Its invocation name is **`home switch`**.

- Three custom intents, `TurnOnIntent`, `TurnOffIntent` and `StatusIntent`, each with one slot, `device`, of the custom type `DEVICE`.
- **`DEVICE`'s values are a recognition hint**, not the device list: Alexa passes unlisted words through, and the code matches whatever arrives against openHAB's names. Synonyms map other words onto a name: "geyser", "geezer" and "water heater" for "home geyser". When a device is added in openHAB, add its name here too, so Alexa hears it well.
- **There is no dialog model** and the code never elicits a slot. So there's no build-order trap: the model and the code can deploy in either order. `test_interaction_model.py` pins that, and the model's agreement with the code.
