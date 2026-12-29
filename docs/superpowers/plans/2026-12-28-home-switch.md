# Home Switch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An Alexa custom skill, "home switch", that turns openHAB `Switch` items on and off and says whether one is on, talking to openHAB's REST API directly.

**Architecture:** A new subproject `openhab-alexa/` (package `openhab_alexa`) shaped like `homebox-alexa/` minus Redis, the worker and the model: one FastAPI service with the same two request gates, ask-sdk handlers, and a small synchronous httpx client for openHAB.

**Tech Stack:** Python 3.11 container (local venv `python3.14`), FastAPI, uvicorn, httpx, pydantic-settings, ask-sdk-core, ask-sdk-webservice-support, the pinned `oscrypto` commit; pytest, respx, ruff.

**Spec:** `docs/superpowers/specs/2026-12-28-home-switch-design.md`

## Global Constraints

- Shares nothing with any other subproject: no imports across projects; code copied from `homebox-alexa/` is owned here.
- Public repo: no real hostnames, IPs, tokens, skill IDs or tunnel names in tracked files; examples use `homeswitch.example.com`.
- `requires-python = ">=3.10"`; container `python:3.11-slim`; local venv `python3.14 -m venv .venv`.
- uvicorn runs with `--no-access-log`; host port `8083`, container port `8080`.
- `OPENHAB_URL` default `http://host.docker.internal:8080`; every openHAB call sends `Accept: */*` and `Authorization: Bearer <OPENHAB_TOKEN>`; timeout `OPENHAB_TIMEOUT_S` = `3.0`.
- Invocation name `home switch`; display name `Home Switch`; locales en-US and en-IN.
- Exact copy from the spec's table: "Turned on {name}." / "Turned off {name}." / "{name} was already on." / "{name} is on." / "{name} is off." / "openHAB doesn't know whether {name} is on right now." / "I can't reach openHAB right now." / "Okay."
- No commits: the user hasn't asked for one. Files stay uncommitted for their review.

## Review Focus

- An `alexa` item whose `config` is missing or whose `config.name` is empty → spoken name falls back to `label`, then `name` (Task 1).
- Punctuation and case in the transcript ("Drive-Way Light.") → still an exact match (Task 2).
- A device name containing `&` or `<` → speech stays valid SSML (Task 3).
- Entity resolution with `ER_SUCCESS_NO_MATCH` → the raw words are used (Task 3).
- openHAB answers the command with a non-2xx (item deleted since the list) → "I can't reach openHAB right now.", session ends, nothing crashes (Tasks 1, 3).

---

### Task 1: Scaffold, settings and the openHAB client

**Files:**
- Create: `openhab-alexa/pyproject.toml`, `.gitignore`, `.dockerignore`, `src/openhab_alexa/__init__.py`, `src/openhab_alexa/config.py`, `src/openhab_alexa/openhab.py`
- Test: `openhab-alexa/tests/conftest.py`, `tests/test_openhab.py`

**Interfaces:**
- Produces: `Settings` (`skill_id: str = ""`, `verify_requests: bool = True`, `endpoint_token: str = ""`, `openhab_url: str`, `openhab_token: str = ""`, `openhab_timeout_s: float = 3.0`), `get_settings() -> Settings` (lru-cached); `Device(item: str, name: str, state: str)` frozen dataclass; `OpenHABUnavailable(Exception)`; `OpenHABClient(settings, client: httpx.Client | None = None)` with `devices() -> list[Device]` and `command(item: str, command: str) -> None`.
- Test fixtures: `settings` (`_env_file=None`, `verify_requests=False`, `openhab_url="http://openhab.test"`, `openhab_token="oh.test-token"`), `ITEMS` (geyser `Switch` ON with `config.name` "Home Geyser"; light `Switch` OFF with `config.name` "Drive Way Light"; a `Number` with alexa metadata; a `Switch` without metadata), `mock_items(respx_mock, items=ITEMS)`.

- [ ] **Step 1:** Write `pyproject.toml` (dependencies as homebox-alexa minus `redis`, dev minus `fakeredis`), `.gitignore` (`.env`, `.venv/`, `__pycache__/`, `*.egg-info/`, `.pytest_cache/`, `.ruff_cache/`, `.idea/`), and create the venv: `python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"`. Expected: installs cleanly.
- [ ] **Step 2: Failing tests** in `tests/test_openhab.py`:
  - `test_devices_are_alexa_switches_named_from_metadata`: `[(d.item, d.name, d.state) for d in devices()] == [("ESP32HomeGeyserSwitch", "Home Geyser", "ON"), ("ESP32ACRelayX1LightSwitch", "Drive Way Light", "OFF")]`; request query has `metadata=alexa`.
  - `test_every_call_sends_the_token_and_accept_any`: `Authorization == "Bearer oh.test-token"`, `Accept == "*/*"`.
  - `test_name_falls_back_to_label_then_item_name`: config missing → label; label empty too → item name.
  - `test_command_posts_plain_text`: POST `/rest/items/ESP32HomeGeyserSwitch`, body `b"ON"`, `Content-Type` starts with `text/plain`.
  - `test_failures_are_unavailable` (parametrised): connect error, timeout, 401, 500 on list, 404 on command, non-JSON and non-list body → `OpenHABUnavailable`.
- [ ] **Step 3:** Run `.venv/bin/python -m pytest tests/test_openhab.py -q`. Expected: fail on import.
- [ ] **Step 4:** Implement `config.py` and `openhab.py`. Item names in URLs are percent-quoted. The exception message carries the status code or exception class, never the token.
- [ ] **Step 5:** Run the same command. Expected: all pass.

### Task 2: Matching what was said

**Files:**
- Create: `openhab-alexa/src/openhab_alexa/devices.py`
- Test: `openhab-alexa/tests/test_devices.py`

**Interfaces:**
- Consumes: `Device`.
- Produces: `compact(phrase: str) -> str` (lowercase, non-alphanumerics to spaces, one leading "the"/"my"/"a"/"an" dropped, then spaces removed); `find(phrase: str, devices: list[Device]) -> list[Device]` (exact matches if any, else partial matches with `len(compact(phrase)) >= 3`; order preserved; empty phrase → `[]`).

- [ ] **Step 1: Failing tests:** "geyser", "the geyser", "home geyser", "Home Geyser." → geyser; "driveway light", "drive way light", "Drive-Way Light" → light; "light" → light; "fan" → `[]`; "" → `[]`; "ge" → `[]`; two devices "Porch Light" and "Drive Way Light" with "light" → both; with "porch light" → only porch (exact beats partial).
- [ ] **Step 2:** Run `pytest tests/test_devices.py -q`. Expected: fail.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: pass.

### Task 3: The skill

**Files:**
- Create: `openhab-alexa/src/openhab_alexa/skill.py`
- Test: `openhab-alexa/tests/envelopes.py`, `tests/test_skill.py`

**Interfaces:**
- Consumes: `OpenHABClient`, `OpenHABUnavailable`, `Device`, `find`.
- Produces: `TURN_ON_INTENT = "TurnOnIntent"`, `TURN_OFF_INTENT = "TurnOffIntent"`, `STATUS_INTENT = "StatusIntent"`, `DEVICE_SLOT = "device"`, `DEVICE_TYPE = "DEVICE"`, `CUSTOM_INTENTS`, `BUILT_IN_INTENTS` (Help, Cancel, Stop, NavigateHome, Fallback), `build_skill(settings: Settings, oh: OpenHABClient) -> Skill`; `join_names(names: list[str]) -> str` ("A", "A and B", "A, B and C").
- `envelopes.py`: `launch()`, `intent(name, slots=None, resolved=None)` (resolved: slot → canonical value, as an `ER_SUCCESS_MATCH` authority), `session_ended()`, `dispatch(skill, envelope) -> Turn` with `speech`, `ends_session`, `reprompt`.

- [ ] **Step 1: Failing tests**, one per row of the spec's table (with `respx` openHAB), plus: resolved "home geyser" from raw "water heater" turns on the geyser; `ER_SUCCESS_NO_MATCH` falls back to the raw words; a command 404 → "I can't reach openHAB right now." and ends; a device named "Tom & Jerry" yields speech containing `Tom &amp; Jerry`; the already-on case still POSTs `ON`; status never POSTs; SessionEnded returns no speech; launch with openHAB down still listens, without names.
- [ ] **Step 2:** Run `pytest tests/test_skill.py -q`. Expected: fail.
- [ ] **Step 3:** Implement the handlers: `LaunchHandler`, `SwitchHandler` (on/off), `StatusHandler`, `HelpHandler`, `StopHandler` (Stop, Cancel), `FallbackHandler` (Fallback, NavigateHome), `SessionEndedHandler`, a catch-all exception handler ("Sorry, something went wrong." and ends). `skill_id` is set on the builder when configured. Slot reading takes `slot_value.value` or `value`, and the first `ER_SUCCESS_MATCH` resolution's name.
- [ ] **Step 4:** Run. Expected: pass.

### Task 4: The endpoint

**Files:**
- Create: `openhab-alexa/src/openhab_alexa/main.py`
- Test: `openhab-alexa/tests/test_endpoint.py`

**Interfaces:**
- Consumes: `get_settings`, `OpenHABClient`, `build_skill`.
- Produces: module globals `settings`, `oh`, `skill`, `app`; routes `GET /health`, `POST /alexa`, `POST /alexa/{token}`.

- [ ] **Step 1: Failing tests** (reload the module under env, as homebox-alexa's `build_main` does): unsigned → 400 `{"detail": "invalid request signature"}`; right token unsigned → 400; wrong token → 404 `{"detail": "not found"}`; bare `/alexa` with a token configured → 404; prefix and suffix of the token → 404; bare path without a token → 400; `/health` with openHAB up → 200 `{"status": "ok", "openhab": true, "devices": 2}`; down → 503 `{"status": "degraded", "openhab": false, "devices": 0}`.
- [ ] **Step 2:** Run `pytest tests/test_endpoint.py -q`. Expected: fail.
- [ ] **Step 3:** Implement, copying homebox-alexa's gates; lifespan warns for unset `SKILL_ID`, `ENDPOINT_TOKEN`, `OPENHAB_TOKEN`.
- [ ] **Step 4:** Run. Expected: pass.

### Task 5: Interaction model and manifest

**Files:**
- Create: `openhab-alexa/alexa/interaction-model.json`, `alexa/skill-manifest.example.json`
- Test: `openhab-alexa/tests/test_interaction_model.py`

**Interfaces:**
- Consumes: the intent and slot constants from Task 3.

- [ ] **Step 1: Failing tests:** invocation name `home switch`; custom intents in the model == `CUSTOM_INTENTS`; every built-in in `BUILT_IN_INTENTS` is declared; each custom intent has exactly one slot, `device` of type `DEVICE`, and every sample uses only `{device}`; samples unique across intents; type `DEVICE` exists with values; no `dialog` section; every manifest example phrase starting "ask home switch " matches a sample.
- [ ] **Step 2:** Run. Expected: fail.
- [ ] **Step 3:** Write the model (samples with and without "the", "turn on/off", "switch on/off", "turn … on/off", "is … on/off/running", "if/whether … is on", "the status of …") and the manifest (PRIVATE, en-US and en-IN, endpoint `https://homeswitch.example.com/alexa/<ENDPOINT_TOKEN>`, Wildcard).
- [ ] **Step 4:** Run the whole suite and `ruff check src tests`. Expected: all pass, no lint errors.

### Task 6: Running it, and the docs

**Files:**
- Create: `openhab-alexa/Dockerfile`, `compose.yaml`, `.env.example`, `deploy/cloudflared-ingress.yml`, `deploy/DEPLOY.md`, `README.md`, `CLAUDE.md`
- Modify: `CLAUDE.md` (repo root): the layout table, the "side by side" line, the GL752VW line

- [ ] **Step 1:** Write the Dockerfile (as homebox-alexa's, `CMD` uvicorn) and `compose.yaml` (one `api` service, `8083:8080`, `env_file: .env`, `extra_hosts: host.docker.internal:host-gateway`, `restart: unless-stopped`, uvicorn `--no-access-log --workers 1`).
- [ ] **Step 2:** Verify: with a throwaway `.env` copied from `.env.example`, `docker compose config -q` exits 0, then delete it. `docker build` if Docker is available locally; expected exit 0.
- [ ] **Step 3:** Write the runbook: ports, openHAB API token, `.env`, start and `/health`, ufw, the Alexa console, the tunnel (dashboard Public Hostname with the path rule; checks 404/400), the Echo phrases, disabling the official skill, updating.
- [ ] **Step 4:** Update the root `CLAUDE.md`. Run the full suite once more. Expected: all pass.
