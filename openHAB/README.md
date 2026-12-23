# openHAB

Setup notes and REST scripts for the openHAB that runs on the GL752VW (openHAB 5.1.3 in Docker, config in `/openhab/conf` inside the container). openHAB itself is not installed from here. This folder holds what was built on top of it, so the work can be repeated or undone.

This is not an AI service, and it shares nothing with the other subprojects. Home Box AI integration doesn't touch openHAB.

**The repository is public.** Nothing here may hold openHAB's LAN address, the API token, a hostname, or a device's IP address.

## Setup on the dev Mac

The scripts use only Python's standard library, so there's no venv. They read two settings from the environment, or else from `export` lines in `~/.zshrc`:

| Setting | What it is |
|---|---|
| `OPENHAB_URL` | for example `http://<openhab-host>:8080` |
| `OPENHAB_TOKEN` | an API token. Create it in openHAB under your profile → API Tokens. |

Neither value is ever printed. Run the scripts from this folder:

```bash
python3.14 scripts/<name>.py <mode>
```

`out/` is ignored by git. It holds picture previews, test pictures and page backups.

## What's here

| Path | What it does |
|---|---|
| `scripts/openhab_rest.py` | The shared helper: reads the two settings and makes one REST call. |
| `scripts/water_tanks.py` | Water tanks: `plan` / `apply` / `test` / `remove`. See below. |
| `rules/water-tanks.js` | The water-tanks rule's script. JS Scripting; `water_tanks.py apply` uploads it. |
| `sitemap/water-tanks.sitemap.txt` | The lines to paste into `default.sitemap`. |
| `sitemap/default.sitemap` | A copy of the live `default.sitemap` with those lines in it (2026-12-23). Write it back with `docker exec -i <container> sh -c 'cat > /openhab/conf/sitemaps/default.sitemap' < default.sitemap`. |
| `scripts/add_tanks_to_page.py` | Shows the tanks on `DefaultLayoutPage` (`plan` / `apply` / `remove`). It adds one row to each tank's distance block: the picture, half width on a wide screen and full width on a phone, plus label cards for the % and the litres. Applied 2026-12-23. The page from before the change is in `out/DefaultLayoutPage.before-tanks.json`. |
| `scripts/add_geyser.py` | Added the Home Geyser block to the Main UI page `DefaultLayoutPage` (2026-12-23). Kept for the record. |
| `docs/2026-12-23-water-tanks-plan.md` | The water-tanks plan, with the decisions made while building it. |

## Water tanks

Two VL53L1X boards (Tasmota over MQTT) report the water height in cm. Neither board is in its tank yet (2026-12-23), so today's readings come from the bench.

| Tank | Sensor item | Shape | Full |
|---|---|---|---|
| Underground | `ESP32LaserSensorAndAntennaDistance` | box, 200 × 200 cm, 300 cm deep | 12,000 l |
| Overhead | `ESP32LaserSensorAndExtendedAntennaDistance` | upright cylinder, Ø150 × 200 cm | 3,534.29 l |

### The rule `water-tanks`

The rule runs when either reading changes, and at startup. For each tank it sets three items:

| Item | Content |
|---|---|
| `…TankLevel` | % full, 0–100, rounded to 2 decimals. Shown with `%.2f %%`. |
| `…TankWater` | litres (`Number:Volume`). Shown with `%,.0f %unit%`. |
| `…TankPicture` | a 480 × 360 PNG of the tank with the water at its level, as a `data:image/png;base64` Image state |

How it behaves:
- **The picture is a PNG, not an SVG**, because the openHAB Android app can't decode SVG image data.
- **The picture is redrawn as soon as the level changes** (you asked for this, 2026-12-23). The redraw happens within about 0.1 s, and openHAB pushes it to every open sitemap. A reading that leaves the level the same, to two decimals, doesn't redraw it. On the bench the overhead sensor jitters about once a second, so it sends a new picture of about 15 KB about once a second.
- **A missing reading** (`NULL` or `UNDEF`) sets the % and litres to `UNDEF` and draws a grey "No reading" tank.
- **If a sensor turns out to measure the gap from the top down to the water,** rather than the water height, set `readingIs: 'gap'` for that tank in `rules/water-tanks.js`, then run `apply`.

### Modes of `water_tanks.py`

| Mode | What it does |
|---|---|
| `plan` | Read only. Checks the sensors and reports what exists. |
| `apply` | Creates or updates the items and the rule, runs the rule once, and saves `out/underground.png` and `out/overhead.png`. Run it again after editing the JS. Edits made in the openHAB UI are overwritten. |
| `test` | Builds a temporary copy of the rule on temporary items, feeds it the cases (0, half, full, over full, 5.7 %, no reading), checks the % and litres, saves `out/test-*.png`, then deletes the copy. It never touches the real sensor items. |
| `remove` | Deletes the rule and the six items, plus any test leftovers. |

### The sitemap

`default.sitemap` is a file, so the REST API can't change it. Paste in the lines from `sitemap/water-tanks.sitemap.txt`. To find the file, run these on the GL752VW:

```bash
docker ps --format '{{.Names}}' | grep -i openhab
docker inspect -f '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}' <container>
```

Back up the file before editing it.

### Undo

1. Run `python3.14 scripts/water_tanks.py remove`.
2. Remove the pasted lines, or restore the sitemap backup.

## Gotcha

openHAB 5.1 answers `400` to `GET /rest/items/{name}/state` when the request sends `Accept: application/json, text/plain`. That's why the helper sends `Accept: */*`.
