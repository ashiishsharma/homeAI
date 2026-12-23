# Water tanks in openHAB: % full, litres and a tank picture (sitemap first)

## Context

The GL752VW's openHAB (5.1.3, Docker, config in `/openhab/conf`) has two Tasmota VL53L1X boards reporting over MQTT. Their `…Distance` items are `Number:Length` in cm.

| Tank | Sensor item | Shape | Full |
|---|---|---|---|
| Underground | `ESP32LaserSensorAndAntennaDistance` | box, 200 × 200 cm, 300 cm deep | 12,000 l |
| Overhead | `ESP32LaserSensorAndExtendedAntennaDistance` | upright cylinder, Ø150 cm, 200 cm high | 3,534.29 l (π·75²·200 cm³) |

You want each tank's % full to two decimals, the litres available, and a picture of how full it is. It goes on the `default` sitemap first and the Main UI page later. It must show **both in the openHAB web UI and in the openHAB phone app**.

What we know so far:
- You say each reading is the water height. The sensors aren't in the tanks yet, so today's readings (17.1 cm and 20.5 cm) are bench values.
- This work is separate from Home Box and shares nothing with it.
- **It lives in a new root folder, `homeAI/openHAB/`** (you asked for this, 2026-12-23). The folder holds this plan, the docs, and every source file that sets up openHAB. The repo is public, so nothing in the folder may contain the LAN address, the token, or any hostname. Scripts read the address from `OPENHAB_URL` and the token from `OPENHAB_TOKEN`.
- This file used to hold the Home Box plan. That plan is kept in `docs/superpowers/specs/2026-12-12-home-box-design.md` and `home-box-plan.md`.

What decides the design:
- **The `default` sitemap is a file, not UI-managed.** I can't change it through the REST API, so you paste in the sitemap lines. Everything else (items and the rule) I create through the API, as I did the geyser block.
- **The phone app can't show SVG pictures.** The Android app turns an Image item's `data:image/…;base64` state into a picture with `BitmapFactory.decodeByteArray`; I checked `WidgetImageView.kt` in openhab-android. That function decodes PNG but not SVG. So the picture must be a **PNG**, which both the web UI and the app can show.
- **openHAB can draw a PNG itself.** The JS Scripting add-on is installed and can use Java's image classes. openHAB's own Chart element is drawn the same way on the server, so drawing works in this kind of container.

## Approach

All the work happens inside openHAB, with no files to copy except the sitemap edit. One rule watches the two sensor items. On each change, for each tank, it:
1. computes % full = reading ÷ tank height × 100, kept between 0 and 100 and rounded to 2 decimals;
2. computes the litres = % × the tank's full volume;
3. draws a PNG of the tank with the water at that exact level;
4. updates three new items per tank.

### New items (created with `PUT /rest/items/{name}`, UI-managed like the existing ones)

| Item | Type | Display |
|---|---|---|
| `UndergroundTankLevel`, `OverheadTankLevel` | `Number` | `stateDescription` pattern `%.2f %%`, read-only. A plain Number, so it shows as `5.70 %`. |
| `UndergroundTankWater`, `OverheadTankWater` | `Number:Volume`, `unit` metadata `l` | pattern `%,.0f %unit%`, for example `684 l` |
| `UndergroundTankPicture`, `OverheadTankPicture` | `Image` | state is `data:image/png;base64,…` |

### Rule `water-tanks` (created with `POST /rest/rules`, a JS Scripting script action)

- **Triggers:**
  - a state change on either `…Distance` item;
  - system start level 100, so the picture is redrawn after a restart.
- **Each run recomputes both tanks.** This is simple, and there's no need to read the event.
- **The tank table at the top of the script:** `heightCm`, `litresFull`, the item names and the shape for each tank, plus `readingIs: 'height'`. If, once installed, a sensor turns out to measure the gap from the top down to the water, that one value changes to `'gap'`, which uses (height − reading).
- **No reading** (`NULL`/`UNDEF`): the % and litres items are set to `UNDEF`, and the picture shows a grey "no reading" tank.
- **Drawing,** done through Java interop: a `java.awt.image.BufferedImage` with anti-aliasing, saved as PNG by `javax.imageio.ImageIO`, base64-encoded with `java.util.Base64`, then `postUpdate` on the Image item.
  - The image is landscape, about 480 × 360 px, and readable on both light and dark themes.
  - **Underground:** a box drawn at its real 2:3 proportions, with its top at a ground line and soil on either side.
  - **Overhead:** an upright cylinder at its 3:4 proportions, with elliptical top and bottom, on short legs.
  - The water fills exactly the computed fraction of the inside height, and the water surface is an ellipse on the cylinder.
  - Tick marks at 25, 50 and 75 %.
  - The % and litres are also drawn as text beside the tank, if fonts work in the container. If not, the picture is shapes only; the text lines below it carry the numbers either way.

### Sitemap lines (you paste them)

Each set of lines goes inside its tank's existing frame, after the `Text item=…Distance` line, so the raw reading stays visible.

In the frame `ESP32Laser Sensor And Antenna - VL53L1X Laser Distance Sensor`:
```
Image item=UndergroundTankPicture label="Underground tank"
Text item=UndergroundTankLevel label="Water filled [%.2f %%]"
Text item=UndergroundTankWater label="Water available [%,.0f %unit%]"
```

In the frame `ESP32Laser Sensor And Extended Antenna - VL53L1X Laser Distance Sensor`:
```
Image item=OverheadTankPicture label="Overhead tank"
Text item=OverheadTankLevel label="Water filled [%.2f %%]"
Text item=OverheadTankWater label="Water available [%,.0f %unit%]"
```

## The `openHAB/` folder

```
openHAB/
  README.md                          what this folder is, how to set OPENHAB_URL and OPENHAB_TOKEN, how to run each script, how to undo
  .gitignore                         .env, __pycache__/, out/
  docs/2026-12-23-water-tanks-plan.md  this plan, approved copy
  scripts/openhab_rest.py            shared helper: get the URL and token from the environment, or else from ~/.zshrc (never printed); call()
  scripts/water_tanks.py             plan | apply | test | remove
  scripts/add_geyser.py              today's geyser-block script (already applied), kept for the record and switched to openhab_rest
  rules/water-tanks.js               the rule's script; water_tanks.py uploads it
  sitemap/water-tanks.sitemap.txt    the lines you paste into default.sitemap
  out/                               ignored by git: picture previews and page backups (the geyser backup moves here from the scratchpad)
```

- Python standard library only, so the folder needs no venv. Run the scripts from `openHAB/` as `python3.14 scripts/<name>.py`.
- **Root `CLAUDE.md`:**
  - add an `openHAB/` row to the Layout table: "setup notes and REST scripts for the GL752VW's openHAB (sitemap, Main UI pages, rules); not an AI service; shares nothing with the other subprojects";
  - widen the opening line to "AI services and home automation".
- **Leak check:** before any commit, run `git grep -nE "192\.168\.|oh\.[A-Za-z0-9]+\.|OPENHAB_TOKEN=" -- openHAB` plus the usual tunnel-domain and hostname check. All of them must find nothing.
- **Git:**
  - the work goes on a new branch `openhab`;
  - I commit only when you say, with no Co-Authored-By line;
  - you push;
  - it goes into main by rebase or fast-forward.

## Steps

0. **The address, once.** You add `export OPENHAB_URL="http://<openhab-host>:8080"` to `~/.zshrc` on the dev Mac, with the real address and next to the token, for example with a single `echo … >> ~/.zshrc`.
1. **Create `openHAB/`** with the layout above and the `CLAUDE.md` row.
   - Copy this plan to `docs/`.
   - Move the geyser script into `scripts/`, with its hard-coded address replaced by `openhab_rest`.
   - Write `water_tanks.py` and `rules/water-tanks.js`.
2. **`plan`.** The script checks that:
   - both `…Distance` items exist and are `Number:Length`;
   - none of the six new items and no rule `water-tanks` exist yet.

   It then prints what it would create.
3. **`apply`.** It creates the six items, then the rule, then runs the rule once (`POST /rest/rules/water-tanks/runnow`). Then it reads back:
   - the six states;
   - the rule's status.
4. **Look at the pictures.** The script decodes both PNGs into `openHAB/out/`, and I open them to check the drawing.
5. **`test`.** The script posts temporary state *updates* (not commands, so nothing switches) to each `…Distance` item, then puts the real readings back at the end. It uses:
   - 0 cm;
   - half the tank height;
   - the full height;
   - a value above the tank height, to check the 0–100 limit.

   After each one it checks the %, the litres and the picture. The next Tasmota report overwrites anything left over.
6. **You edit the sitemap on the GL752VW,** with single-line commands:
   - `docker ps --format '{{.Names}}' | grep -i openhab` to find the container;
   - `docker inspect -f '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}' <name>` to find where `/openhab/conf` lives on the host;
   - `cp …/sitemaps/default.sitemap …/sitemaps/default.sitemap.bak`;
   - then paste the lines above with an editor.

   openHAB reloads the sitemap file on save. If you'd rather, paste the file's contents to me and I'll send back the whole edited file. Once it's final, I put the whole sitemap into `openHAB/sitemap/default.sitemap` as the tracked copy, after checking it holds no addresses.
7. **Wrap up:**
   - update `openHAB/README.md` with what's now live;
   - run the leak check;
   - save to memory, in `openhab-setup.md`: the items, the rule, the decisions, and that openHAB work lives in `homeAI/openHAB/`;
   - then ask you whether to commit.

**To roll back:** `python3.14 scripts/water_tanks.py remove` deletes the rule and the six items. Then restore `default.sitemap.bak`.

**If step 3 shows that openHAB can't draw** (the picture item stays empty and the rule reports an error), stop and come back to you with options, instead of improvising.

## Verification

- **Through the API, after `apply`:**
  - with today's bench readings, `UndergroundTankLevel` = 5.70 and `OverheadTankLevel` = 10.25;
  - the litres are 684 l and 362 l;
  - both picture states start with `data:image/png;base64,` and decode to valid PNGs.
- **`test` cases:**
  - 0 → 0.00 % and 0 l;
  - half height → 50.00 % (6,000 l and 1,767 l);
  - full height → 100.00 % (12,000 l and 3,534 l);
  - a value above full height → 100.00 %;
  - the pictures match each case.

  Afterwards the real readings are back.
- **In the web UI:** `http://<openhab>:8080/basicui/app?sitemap=default` shows each tank's picture, % and litres, and the picture changes when the next reading arrives.
- **In the phone app:** the same sitemap shows the PNG picture and both numbers (you check this on your phone).
- **Once the sensors are in the tanks:** compare the % with a dipstick or by eye. If the sensor turns out to measure the gap to the water, change `readingIs` to `'gap'` for that tank.

## As built (2026-12-23): where it differs from the plan

- **The picture is redrawn as soon as the level changes.**
  - My first build limited redraws to once every 10 s, because the overhead bench sensor reports about once a second. A 15 s cron trigger made sure the last change was still drawn.
  - You asked for an immediate refresh, so both the limit and the cron trigger are gone.
  - The rule still skips a redraw when the level, to two decimals, is unchanged.
  - Measured result: 23 readings in 30 s gave 23 redraws, each 23–90 ms after the level changed.
- **`test` never touches the real sensor items.** The plan was to post fake readings to them. A sensor that reports every second would overwrite a fake value before it could be checked. So `test` instead:
  - builds a temporary copy of the rule on temporary items;
  - checks six cases per tank;
  - deletes the copy.

  The copy also writes any script error into a temporary String item, because errors otherwise go only to openhab.log.
- **The level state is stored as plain numbers,** such as `5.7` (openHAB drops the trailing zero). Two decimals come from the display pattern `%.2f %%`.
- **Problems found while building:**
  - openHAB 5.1 answers `400` to `/items/{name}/state` when the request sends `Accept: application/json, text/plain`, so the helper sends `*/*`;
  - GraalJS won't pass a JS number to a Java `float` parameter unless a float can hold it exactly, so coordinates are rounded and fractions go through `Math.fround`;
  - `Arc2D.OPEN` has to be read from `Arc2D`, not `Arc2D$Double`.
- **The community "Tank widget"** (community.openhab.org/t/tank-widget/154288, by DiegoDf, published, no license stated):
  - It's a Main UI widget: an SVG tank filled by a gradient up to `items[levelItem].state + '%'`, with dark-theme colours and a fill animation.
  - It can't be used in a sitemap or the sitemap view of the phone app.
  - For the Main UI step it fits as is, because `…TankLevel` is already a 0–100 % item. Install it from openHAB's add-on store (UI widgets) rather than copying its code here, since it has no license.

- **Main UI page, done the same day at your request.**
  - `scripts/add_tanks_to_page.py` added one `oh-grid-row` to each tank's distance block on `DefaultLayoutPage`. The row holds:
    - an `oh-image-card` for `…TankPicture`, with `width` 100 and `medium` 50;
    - two `oh-label-card`s for `…TankLevel` and `…TankWater`, with `width` 50 and `medium` 25.
  - The titles are item names, matching the rest of the page.
  - The cards show the formatted values, such as `9.70 %` and `343 l`.
  - The community tank widget wasn't needed.

## Later, not now

- The same items on the Main UI page `DefaultLayoutPage`: an `oh-image-card` for the picture and label cards for the % and litres.
