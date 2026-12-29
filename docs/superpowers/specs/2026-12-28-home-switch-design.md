# Home Switch: switch openHAB devices from the Echo Dot

Status: approved by the user, 2026-12-28 ("plans looks fine, go ahead and implement it"). Lines marked *(my call)* were filled in while writing this up.

## Why

The household's two Alexa-controlled devices are openHAB items on the GL752VW: the **Home Geyser** (water heater) and the **Drive Way Light**. Until 2026-12-27 Amazon's official openHAB skill drove them, and that skill only reaches openHAB through myopenhab.org. openHAB's cloud connector can attach to one cloud at a time, and it now points at the self-hosted openHAB Cloud, to get push notifications onto the phone. So Alexa lost both devices.

The user kept the self-hosted cloud and chose to build their own skill, **"built like my others"** (the three skills in this repo), with scope **B: on/off plus status** ("is the geyser on?").

## Goals, non-goals, anti-goals

**Goals:**
- "Alexa, ask home switch to turn on the geyser", "…to turn off the driveway light", "…is the geyser on?" work as one-shots: one request, one answer, and the session ends.
- "Alexa, open home switch" says what it can switch and listens once.
- Devices come from openHAB, not from this repo. An item tagged for Alexa in openHAB is controllable without a code change.
- Works with myopenhab.org and the self-hosted cloud both out of the path: the skill talks to openHAB's REST API on the same machine.

**Non-goals:**
- Dimmers, colours, thermostats, scenes or anything but on/off. Only `Switch` items are offered. *(my call: scope B)*
- Group items, even with `groupType` Switch. *(my call)*
- Saying "Alexa, turn on the geyser" without the invocation name. That needs a smart home skill, which needs AWS Lambda and account linking; the user chose a custom skill.
- A model, a queue or a worker. A switch needs no interpretation.
- Routines, timers ("turn the geyser off in an hour"), or a list of everything that's on.

**Anti-goals:**
- **Anyone on the internet switching the geyser.** Every request passes the same two gates as Home Box (below).
- **Re-coupling Alexa to a cloud.** Nothing goes through myopenhab.org or the self-hosted openHAB Cloud.
- **Sharing anything with another subproject.** Its own compose project, port, `.env`, endpoint token, skill and tunnel hostname, per the repo rule.
- **Claiming a state it doesn't know.** A `NULL` or `UNDEF` state is said as unknown, never as off.

## Approaches

Considered 2026-12-28; there was one sensible way, which the user approved:

- **A new subproject, `openhab-alexa/`, copying homebox-alexa's skeleton without its AI parts.** ← **chosen.** FastAPI + ask-sdk, the same two request gates, one `api` service on the GL752VW next to openHAB.
- **Inside homebox-alexa.** Rejected: the repo rule is that subprojects share nothing, and a bug here could take down a working skill.
- **Through the self-hosted openHAB Cloud** (its proxy host). Rejected: openHAB is on the same machine, so it only adds a hop, and it makes Alexa depend on a cloud again, which is what broke it.

## The design

### Talking to it

Invocation name **`home switch`**; skill display name **Home Switch**; locales en-IN and en-US, like the others.

| Said | Answer | Session |
|---|---|---|
| "ask home switch to turn on the geyser" | "Turned on Home Geyser." | ends |
| same, while openHAB already says ON | "Home Geyser was already on." (the command is still sent) | ends |
| "ask home switch to turn off the driveway light" | "Turned off Drive Way Light." | ends |
| "ask home switch if the geyser is on" / "is the geyser on" | "Home Geyser is on." / "…is off." | ends |
| status when openHAB has `NULL`/`UNDEF` | "openHAB doesn't know whether Home Geyser is on right now." | ends |
| "open home switch" | "Home Switch here. I can switch Home Geyser and Drive Way Light, or tell you if one is on. What would you like?" | listens |
| help | the same list | listens |
| an unknown device | "I don't know a device called fan. I can switch Home Geyser and Drive Way Light. Which one? Say, for example, turn on Home Geyser." | listens |
| a name matching two devices | "Did you mean A or B? Say, for example, turn on A." | listens |
| no device said ("turn on") | "Which device? For example, say turn on Home Geyser." | listens |
| stop / cancel | "Okay." | ends |
| anything else (fallback) | "I can turn a device on or off, or tell you if it's on. …" | listens |
| openHAB unreachable or refusing | "I can't reach openHAB right now." | ends |

A turn that listens expects a whole request again ("turn on the geyser"), and every question says so with an example: a bare name ("the driveway light") matches no intent reliably and could land on the wrong one *(changed after the final review, 2026-12-28)*. There is **no dialog model and no slot elicitation** *(my call)*: that keeps the interaction model free of the build-order trap Home Box has, at the cost of the user repeating the verb. Launch with openHAB down still answers, without the device names.

Speech escapes device names for SSML.

### Devices

`GET /rest/items?metadata=alexa` once per request that needs devices. A device is an item with an `alexa` metadata entry and `type` `Switch`. Its spoken name is the first non-empty of: the metadata's `config.name`, the item's `label`, the item's `name`. (Today the labels are the bare item names, `ESP32HomeGeyserSwitch`, and the names Alexa used are in `config.name`, so the order matters.) The same response carries the state, so a status question is one call, and a switch is two (list, then `POST /rest/items/{name}` with `ON`/`OFF` as `text/plain`).

### Matching what was said

The interaction model has a custom slot type `DEVICE` whose values are the device names with synonyms ("geyser", "water heater"; "driveway light", "drive way"). It's a recognition hint: Alexa passes unlisted words through too. The code tries the entity-resolution canonical value first, then the raw words.

Each phrase is lowercased, stripped of punctuation and a leading "the"/"my"/"a"/"an", and compared with each device's spoken name:

1. **Exact**: equal once spaces are removed ("drive way light" = "Drive Way Light" = "driveway light").
2. **Partial**: the phrase, spaces removed and at least 3 letters, is inside the name with spaces removed ("geyser" in "homegeyser").

Exact matches win over partial ones. One device is the answer; two or more is a which-one question; none is "I don't know a device called …". *(my call)*

### openHAB access

`OPENHAB_URL` defaults to `http://host.docker.internal:8080` (`extra_hosts: host-gateway`), with `OPENHAB_TOKEN`, an API token the user creates in openHAB, sent as `Authorization: Bearer`. Every call sends `Accept: */*` (openHAB 5.1 answers 400 to some combined Accept headers; see `../../openHAB/README.md`). Each call has a 3 s timeout (`OPENHAB_TIMEOUT_S`), so a switch stays within Alexa's ~8 s. Any failure (connect, timeout, non-2xx, bad JSON) is one exception, spoken as "I can't reach openHAB right now." and logged with the status code, never the token.

### The service

- One compose service, `api`, uvicorn with `--no-access-log` (the token is in the path), one worker. Host port **8083** *(my call: 8080 is openHAB's, 8082 Home Box's; checked free at deploy)*, 8080 inside.
- Routes, as in Home Box: `POST /alexa/{token}` (path token, `secrets.compare_digest`, 404 on mismatch), then Amazon's signature and timestamp checks and `SKILL_ID` (400 on a bad signature). `POST /alexa` is 404 while a token is configured. `GET /health` reports `{"status", "openhab", "devices"}`, 503 when openHAB doesn't answer.
- Startup warns when `SKILL_ID`, `ENDPOINT_TOKEN` or `OPENHAB_TOKEN` is unset.
- The tunnel gets a **new hostname** with path `^/alexa/[A-Za-z0-9_-]+$` to `http://localhost:8083`. The GL752VW's tunnel runs from a token, so its hostnames are probably set in the Cloudflare dashboard. `/health` is never routed.
- With ufw active, this project's subnet may need a rule to reach host port 8080, as Home Box needs one for 3100.

### Tests

Hermetic, like Home Box: `respx` stands in for openHAB, and envelopes go through the real ask-sdk dispatch. They cover matching, the client (headers, body, errors, which items count as devices), every row of the table above, the endpoint gates and `/health`, and the interaction model's agreement with the code.

### After it works

Disable the official openHAB skill in the Alexa app, so the two now-offline devices stop showing.

## Left to the builder

Exact sample utterances and synonyms, wording of help and fallback, and the layout of the deploy runbook.
