# Deploying Home Switch to the GL752VW

A start-to-finish runbook. Everything below runs **on the GL752VW** unless a step says otherwise.

This service runs **beside** what's already on that machine (openHAB, Home Box, MediaCMS and the cloudflared tunnel) and shares nothing with them: its own compose project, port (8083), `.env`, skill, endpoint token, openHAB API token and tunnel hostname. Nothing here stops, edits or replaces anything already running.

## At a Glance

1. Check the port.
2. Create an openHAB API token.
3. Fill in `.env`.
4. Start it and check `/health`.
5. If openHAB is unreachable from the container, open the firewall.
6. Set up the skill in the Alexa console.
7. Wire the tunnel.
8. Try it on the Echo.
9. Retire the official openHAB skill.

## Before You Start

- **This code on the GL752VW**, in the homeAI checkout: `cd ~/Workspace/homeAI && git pull`, then `cd openhab-alexa`.
- **The skill**, created in the Alexa developer console: *Create Skill*, display name "Home Switch", type **Custom**, hosting **Provision your own**, template *Start from scratch*. Its **Skill ID** is on *Build → Endpoint* and looks like `amzn1.ask.skill.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`.
- **The devices in openHAB**: `Switch` items with `alexa` metadata. They're spoken under the metadata's `name`, so check it's what you say aloud (Main UI → Items → the item → Metadata → Alexa).

## 1. Check the Port

```bash
ss -ltn | grep -E ':8083\b'     # must print nothing
```

openHAB holds 8080 and Home Box 8082. If 8083 is taken, pick another free port and change it in `compose.yaml` and in the tunnel rule (step 7).

## 2. Create the openHAB API Token

In openHAB's Main UI, click your user name at the bottom left, then **API Tokens → Create new API token**. Name it `home-switch`, so it can be revoked on its own. openHAB shows it **once**: copy it straight into `.env` (step 3).

Check it, without putting it into your shell history:

```bash
read -rs OH && echo
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $OH" -H 'Accept: */*' \
  'http://localhost:8080/rest/items?metadata=alexa'      # 200
unset OH
```

A `401` means the token is wrong.

## 3. Fill In `.env`

```bash
cp .env.example .env && chmod 600 .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # ENDPOINT_TOKEN: a new one, never another skill's
$EDITOR .env      # SKILL_ID, ENDPOINT_TOKEN, OPENHAB_TOKEN
```

## 4. Start It

```bash
docker compose up -d --build
docker compose logs --tail 20 api     # no "is unset" warnings
curl -s localhost:8083/health
# {"status":"ok","openhab":true,"devices":2}
```

`devices` counts the Alexa-tagged switches. If `openhab` is `false`, the reason is in `docker compose logs api`:

| What you see | Cause |
|---|---|
| `HTTP 401` in the log | the token: step 2 |
| `ConnectTimeout` or `ConnectError` in the log | the firewall: step 5 |
| `"devices":0` with `"openhab":true` | no `Switch` item has `alexa` metadata |

## 5. Let the Container Reach openHAB Through the Firewall

Only if step 4 shows a connect error. First check openHAB listens where the container can reach it, then test from inside the container:

```bash
ss -ltn | grep ':8080\b'     # 0.0.0.0:8080 or *:8080 is fine; 127.0.0.1:8080 is NOT reachable from a container
docker compose exec api python -c "import urllib.request as u; print(u.urlopen('http://host.docker.internal:8080/rest/', timeout=3).status)"
```

If openHAB is bound to `127.0.0.1` only, no firewall rule helps: publish it on all interfaces (or use host networking) in openHAB's own compose file. Otherwise, with ufw active, traffic from a container's network to a host port goes through the host's INPUT chain:

```bash
sudo ufw status       # only if "active":
docker network inspect openhab-alexa_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
sudo ufw allow from <that-subnet> to any port 8080 proto tcp
curl -s localhost:8083/health
```

`docker compose down` deletes the network, and a recreated one can come back with another subnet. If openHAB becomes unreachable after that, re-check the subnet and update the rule.

## 6. The Skill in the Alexa Console

- *Languages*: the skill needs the Echo Dot's language. Use the language drop-down at the top left → **Language settings** → add **English (IN)** and **English (US)** if either is missing.
- *Sync locales*, on the same **Language settings** page: turn it on for English, with **English (IN)** as the primary locale and **English (US)** as secondary. From then on, building English (IN) copies its interaction model to English (US), so every model change is pasted and built **once**. The primary always wins: anything edited directly in English (US) is overwritten at the next sync. That's fine here, since both locales use the same model. To give one locale its own wording, turn sync off first.
- *Build → Interaction Model → JSON Editor*, in **English (IN)**: paste `alexa/interaction-model.json`, then **Save** and **Build Model**. Sync copies it to English (US); switch to English (US) and check that it built too. The invocation name is `home switch`. Without sync, paste and build in each locale.
- *Build → Utterance Profiler*, optional: "if the geyser is on" and "the geyser is on" should both resolve to `StatusIntent`, never `TurnOnIntent`.
- *Build → Endpoint*: **HTTPS**, URL `https://<your hostname>/alexa/<ENDPOINT_TOKEN>`. For the certificate, choose *"My development endpoint is a sub-domain of a domain that has a wildcard certificate from a certificate authority"*.
- Copy the **Skill ID** into `.env` if it isn't there yet, then `docker compose up -d` (**not** `restart`, which keeps the old environment).
- *Test*: enable testing in **Development**.
- *Distribution* is optional for a development skill. The text is in `alexa/skill-manifest.example.json`.

**When you add a device in openHAB later**, add its name to the `DEVICE` slot type here too, in English (IN), and Build again; sync carries it to English (US). Alexa passes unknown names through, but hears listed ones far better.

## 7. Wire the Tunnel

Pick a **new hostname, one label under your zone** (for example `homeswitch.<your zone>`). Cloudflare's free certificate covers only `*.<zone>`, so `a.b.<zone>` fails TLS.

Check how the tunnel is managed:

```bash
docker inspect <cloudflared-container> --format '{{json .Config.Cmd}} {{.HostConfig.NetworkMode}}'
docker inspect <cloudflared-container> --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -c '^TUNNEL_TOKEN='
```

- **It runs from a token** (`--token`, or the count is 1): it's managed from the dashboard and ignores any `config.yml`. Go to Zero Trust → Networks → Tunnels → the tunnel → Configure → **Public Hostname → Add** (newer dashboards may call it *Published application routes*): your hostname, **Path** `^/alexa/[A-Za-z0-9_-]+$`, service **HTTP** `localhost:8083` (with host networking; otherwise the bridge gateway, normally `172.17.0.1:8083`). It applies without a restart.
- **Otherwise**, add the rule from `deploy/cloudflared-ingress.yml` to its `config.yml`, above the catch-all, run `cloudflared tunnel route dns <tunnel> <hostname>`, and restart cloudflared. The restart briefly interrupts everything on the tunnel.

From anywhere:

```bash
curl -s -o /dev/null -w 'wrong token:   %{http_code}\n' -X POST -d '{}' https://<hostname>/alexa/wrong
curl -s -o /dev/null -w 'real token:    %{http_code}\n' -X POST -d '{}' https://<hostname>/alexa/<ENDPOINT_TOKEN>
curl -s -o /dev/null -w 'health closed: %{http_code}\n' https://<hostname>/health
# 404, 400, 404
```

**The 400 is the success signal**: the tunnel reached the service, the token was accepted, and Amazon signature verification rejected the unsigned body. A `200` on the third line means the path rule isn't in effect, so `/health` is public: fix the Path before going on.

## 8. On the Echo

| Say | Expect |
|---|---|
| "Alexa, ask home switch to turn on the geyser" | "Turned on Home Geyser." The geyser switches on. |
| "Alexa, ask home switch if the geyser is on" | "Home Geyser is on." |
| "Alexa, ask home switch to turn off the geyser" | "Turned off Home Geyser." |
| "Alexa, ask home switch to turn on the driveway light" | "Turned on Drive Way Light." |
| "Alexa, ask home switch to turn off the driveway light" | "Turned off Drive Way Light." |
| "Alexa, open home switch", then "is the driveway light on" | the device list, then "Drive Way Light is off." |
| "Alexa, ask home switch to turn on the fan" | "I don't know a device called fan…", listening |

Check each switch actually changes in openHAB's Main UI, and that the other two skills still answer ("Alexa, open home box").

## 9. Retire the Official openHAB Skill

It reaches openHAB only through myopenhab.org, where this openHAB no longer connects, so its two devices just sit offline. In the Alexa app: **More → Skills & Games → Your Skills → openHAB → Disable Skill**. If the two devices remain in the Devices list, delete them there too.

## Operating It

```bash
docker compose ps
docker compose logs -f api       # a line per switch (item, ON/OFF, spoken name), among httpx's request lines
curl -s localhost:8083/health
```

**Rotating a token.** For `ENDPOINT_TOKEN`: change `.env`, run `docker compose up -d`, and update the skill endpoint in the console. For `OPENHAB_TOKEN`: create a new one in openHAB, change `.env`, run `docker compose up -d`, then delete the old one in openHAB.

## Updating

```bash
cd ~/Workspace/homeAI && git pull && cd openhab-alexa
git log --oneline -1                 # note it: it's what you'd roll back to
docker compose up -d --build
curl -s localhost:8083/health
```

If `git diff --stat <old-commit> HEAD -- alexa/` lists `interaction-model.json`, paste it into **English (IN)** and **Build Model**, as in step 6; sync copies it to English (US). Code and model deploy by different routes.

## When Something Goes Wrong

| Symptom | Where to look |
|---|---|
| Alexa: "I can't reach openHAB right now." | `docker compose logs api`: the line names the HTTP status or connect error. Then step 4's table. |
| Alexa: "There was a problem with the requested skill's response" | First `docker compose logs api`: a `Skill ID Verification failed` traceback means `SKILL_ID` in `.env` isn't this skill's (often still the placeholder); fix it and `docker compose up -d`. Otherwise the endpoint didn't answer: run the three tunnel checks in step 7, then `docker compose ps`. |
| Alexa misunderstands the device | Its words are in the "I don't know a device called …" answer. Add them as a synonym in the `DEVICE` type (step 6). |
| A switch is said done but nothing happens | openHAB took the command; the device didn't act. Check the item in Main UI and the device itself (its MQTT link). |
