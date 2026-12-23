"""Water tanks: set up, test or remove the items and the rule that show how full each tank is.

Usage (from openHAB/): python3.14 scripts/water_tanks.py plan|apply|test|remove

  plan    read only: check the sensor items, say what exists and what apply would create
  apply   create or update the six items and the rule "water-tanks" (from rules/water-tanks.js),
          run it once, read back the states, and save both pictures to out/
  test    build a throw-away copy of the rule on temporary items, feed it test readings,
          check the % and litres, save each picture to out/test-*.png, then delete the copy;
          the real sensor items are never touched
  remove  delete the rule and the six items (and any test leftovers)

See docs/2026-12-23-water-tanks-plan.md.
"""

import base64
import os
import sys
import time

from openhab_rest import call

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RULE_JS = os.path.join(ROOT, "rules", "water-tanks.js")
OUT = os.path.join(ROOT, "out")
RULE_UID = "water-tanks"
TEST_RULE_UID = "water-tanks-test"
TEST_PREFIX = "WaterTanksTest_"

# Kept apart from the rule's own table on purpose: the tests check the rule against these.
TANKS = [
    {"key": "Underground", "sensor": "ESP32LaserSensorAndAntennaDistance", "height_cm": 300, "litres_full": 12000.0},
    {"key": "Overhead", "sensor": "ESP32LaserSensorAndExtendedAntennaDistance", "height_cm": 200, "litres_full": 3534.29},
]


def names(tank: dict) -> dict:
    k = tank["key"]
    return {"level": f"{k}TankLevel", "water": f"{k}TankWater", "picture": f"{k}TankPicture"}


def item_specs(tank: dict, prefix: str = "") -> list[tuple[dict, dict]]:
    """(item, metadata by namespace) for the three items of one tank."""
    k = tank["key"]
    n = names(tank)
    read_only = {"readOnly": True}
    return [
        (
            {"type": "Number", "name": prefix + n["level"], "label": f"{k} tank water level"},
            {"stateDescription": {"value": " ", "config": {"pattern": "%.2f %%", **read_only}}},
        ),
        (
            {"type": "Number:Volume", "name": prefix + n["water"], "label": f"{k} tank water available"},
            {
                "unit": {"value": "l"},
                "stateDescription": {"value": " ", "config": {"pattern": "%,.0f %unit%", **read_only}},
            },
        ),
        ({"type": "Image", "name": prefix + n["picture"], "label": f"{k} tank picture"}, {}),
    ]


def put_item(item: dict, metadata: dict) -> None:
    body = {"tags": [], "groupNames": [], **item}
    s, resp = call("PUT", f"/rest/items/{item['name']}", body)
    if s not in (200, 201):
        sys.exit(f"PUT item {item['name']} -> {s}: {resp}")
    for namespace, md in metadata.items():
        s, resp = call("PUT", f"/rest/items/{item['name']}/metadata/{namespace}", md)
        if s not in (200, 201):
            sys.exit(f"PUT metadata {namespace} on {item['name']} -> {s}: {resp}")


def rule_body(uid: str, script: str, sensors: list[str], with_startup: bool) -> dict:
    triggers = [
        {"id": f"changed-{i}", "type": "core.ItemStateChangeTrigger", "configuration": {"itemName": s}}
        for i, s in enumerate(sensors, 1)
    ]
    if with_startup:
        triggers.append({"id": "startup", "type": "core.SystemStartlevelTrigger", "configuration": {"startlevel": 100}})
    return {
        "uid": uid,
        "name": "Water tanks: level, litres and picture" + (" (test copy)" if uid == TEST_RULE_UID else ""),
        "description": "Managed from homeAI/openHAB (scripts/water_tanks.py, rules/water-tanks.js). UI edits are overwritten.",
        "tags": ["WaterTanks"],
        "triggers": triggers,
        "conditions": [],
        "actions": [
            {"id": "script", "type": "script.ScriptAction", "configuration": {"type": "application/javascript", "script": script}}
        ],
    }


def put_rule(body: dict) -> None:
    s, _ = call("GET", f"/rest/rules/{body['uid']}")
    if s == 200:
        s, resp = call("PUT", f"/rest/rules/{body['uid']}", body)
    else:
        s, resp = call("POST", "/rest/rules", body)
    if s not in (200, 201):
        sys.exit(f"saving rule {body['uid']} -> {s}: {resp}")


def wait_idle(uid: str, seconds: float = 20) -> str:
    end = time.time() + seconds
    status = "?"
    while time.time() < end:
        s, rule = call("GET", f"/rest/rules/{uid}")
        if s == 200:
            status = rule.get("status", {}).get("status", "?")
            if status == "IDLE":
                return status
        time.sleep(0.5)
    return status


def state(name: str) -> str:
    s, st = call("GET", f"/rest/items/{name}/state")
    return st if s == 200 else f"<{s}>"


def number(text: str) -> float | None:
    try:
        return float(str(text).split()[0])
    except (ValueError, IndexError):
        return None


def save_picture(data_url: str, filename: str) -> str:
    prefix = "data:image/png;base64,"
    if not data_url.startswith(prefix):
        return f"not a PNG data URL: {data_url[:40]!r}"
    raw = base64.b64decode(data_url[len(prefix):])
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return "decoded data is not a PNG"
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, filename)
    with open(path, "wb") as f:
        f.write(raw)
    width, height = int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
    return f"PNG {width}x{height}, {len(raw)} bytes -> {os.path.relpath(path, ROOT)}"


def expected(tank: dict, height_cm: float) -> tuple[float, float]:
    pct = round(min(100.0, max(0.0, height_cm / tank["height_cm"] * 100)), 2)
    return pct, pct / 100 * tank["litres_full"]


def all_names(prefix: str = "") -> list[str]:
    return [prefix + n for t in TANKS for n in names(t).values()]


def test_extras() -> list[str]:
    """The test copy's own items besides the six: its two readings and its error item."""
    return [TEST_PREFIX + t["sensor"] for t in TANKS] + [TEST_PREFIX + "Error"]


def plan() -> None:
    ok = True
    for t in TANKS:
        s, it = call("GET", f"/rest/items/{t['sensor']}")
        kind = it.get("type") if isinstance(it, dict) else None
        print(f"sensor {t['sensor']}: {s} {kind} state={it.get('state') if isinstance(it, dict) else it}")
        ok = ok and s == 200 and kind == "Number:Length"
    for n in all_names():
        s, it = call("GET", f"/rest/items/{n}")
        print(f"item {n}: {'exists (' + it.get('type') + ')' if s == 200 else 'will be created'}")
    s, _ = call("GET", f"/rest/rules/{RULE_UID}")
    print(f"rule {RULE_UID}: {'exists, apply updates it' if s == 200 else 'will be created'}")
    s, rules = call("GET", "/rest/rules")
    sensors = [t["sensor"] for t in TANKS]
    others = [r["uid"] for r in rules if r["uid"] != RULE_UID and any(x in str(r) for x in sensors)]
    print("other rules using the sensors:", others or "none")
    leftovers = [n for n in all_names(TEST_PREFIX) + test_extras() if call("GET", f"/rest/items/{n}")[0] == 200]
    print("test leftovers:", leftovers or "none")
    print("rule script:", os.path.relpath(RULE_JS, ROOT), f"({os.path.getsize(RULE_JS)} bytes)")
    if not ok:
        sys.exit("A sensor item is missing or not Number:Length; stopping.")


def apply() -> None:
    plan()
    for t in TANKS:
        for item, md in item_specs(t):
            put_item(item, md)
    with open(RULE_JS) as f:
        script = f.read()
    put_rule(rule_body(RULE_UID, script, [t["sensor"] for t in TANKS], with_startup=True))
    print("rule status:", wait_idle(RULE_UID))
    s, resp = call("POST", f"/rest/rules/{RULE_UID}/runnow", {})
    print("run now ->", s, "" if s in (200, 204) else resp)
    time.sleep(3)
    print("rule status:", wait_idle(RULE_UID))
    for t in TANKS:
        n = names(t)
        reading = state(t["sensor"])
        h = number(reading)
        want = expected(t, h) if h is not None else None
        print(f"{t['key']}: reading {reading}")
        print(f"  {n['level']} = {state(n['level'])}   (expected {want[0]:.2f})" if want else f"  {n['level']} = {state(n['level'])}")
        print(f"  {n['water']} = {state(n['water'])}   (expected {want[1]:.1f} l)" if want else f"  {n['water']} = {state(n['water'])}")
        print(f"  {n['picture']}: {save_picture(state(n['picture']), t['key'].lower() + '.png')}")


def remove(prefix: str = "", rule_uid: str = RULE_UID, sensors: list[str] | None = None) -> None:
    s, _ = call("DELETE", f"/rest/rules/{rule_uid}")
    print(f"delete rule {rule_uid}: {s}")
    for n in all_names(prefix) + (sensors or []):
        s, _ = call("DELETE", f"/rest/items/{n}")
        print(f"delete item {n}: {s}")


def test() -> None:
    with open(RULE_JS) as f:
        script = f.read()
    # Point a copy of the rule at temporary items.
    real = [t["sensor"] for t in TANKS] + all_names()
    for n in real:
        if f"'{n}'" not in script:
            sys.exit(f"rules/water-tanks.js doesn't name '{n}'; stopping.")
        script = script.replace(f"'{n}'", f"'{TEST_PREFIX}{n}'")
    # Errors normally go only to openhab.log; the test copy also puts them where the API can read them.
    log_line = "console.error('water-tanks: ' + tank.title + ': ' + e);"
    if log_line not in script:
        sys.exit("The error-logging line was not found in rules/water-tanks.js; stopping.")
    error_item = TEST_PREFIX + "Error"
    script = script.replace(
        log_line,
        log_line + f" items.getItem('{error_item}').postUpdate(String(tank.title + ': ' + e + ' | ' + (e && e.stack)).slice(0, 1500));",
    )
    test_sensors = [TEST_PREFIX + t["sensor"] for t in TANKS]

    failures = []
    try:
        put_item({"type": "String", "name": error_item, "label": "Water tanks test error"}, {})
        for t, sensor in zip(TANKS, test_sensors):
            put_item({"type": "Number:Length", "name": sensor, "label": f"{t['key']} test reading"}, {"unit": {"value": "cm"}})
            for item, md in item_specs(t, TEST_PREFIX):
                put_item(item, md)
        put_rule(rule_body(TEST_RULE_UID, script, test_sensors, with_startup=False))
        print("test rule status:", wait_idle(TEST_RULE_UID))

        def case_values(t):
            hgt = t["height_cm"]
            return [("empty", 0.0), ("half", hgt / 2), ("full", float(hgt)), ("over", hgt + 25.0), ("partial", hgt * 0.057), ("no-reading", None)]

        for i in range(6):
            pictures_before = {t["key"]: state(TEST_PREFIX + names(t)["picture"]) for t in TANKS}
            for t, sensor in zip(TANKS, test_sensors):
                label, value = case_values(t)[i]
                body = "UNDEF" if value is None else f"{value} cm"
                s, resp = call("PUT", f"/rest/items/{sensor}/state", body, content_type="text/plain")
                if s not in (200, 202):
                    sys.exit(f"posting {body} to {sensor} -> {s}: {resp}")
            for t in TANKS:
                label, value = case_values(t)[i]
                n = {k: TEST_PREFIX + v for k, v in names(t).items()}
                deadline = time.time() + 15
                while True:
                    level, water, pic = state(n["level"]), state(n["water"]), state(n["picture"])
                    if value is None:
                        good = level == "UNDEF" and water == "UNDEF"
                        want = "UNDEF"
                    else:
                        pct, litres = expected(t, value)
                        got_pct, got_litres = number(level), number(water)
                        good = (
                            got_pct is not None and abs(got_pct - pct) < 0.005
                            and got_litres is not None and abs(got_litres - litres) < 0.1
                        )
                        want = f"{pct:.2f} % / {litres:.1f} l"
                    # "over" draws the same 100 % as "full", so the rule rightly leaves the picture alone.
                    drawn = pic != pictures_before[t["key"]] or label == "over"
                    if (good and drawn) or time.time() > deadline:
                        break
                    time.sleep(0.5)
                verdict = "ok" if good and drawn else "FAIL"
                if verdict == "FAIL":
                    failures.append(f"{t['key']} {label}")
                print(f"{verdict:4} {t['key']:11} {label:10} level={level} water={water} (want {want}); "
                      f"picture {'redrawn' if drawn else 'NOT redrawn'}: {save_picture(pic, f'test-{t['key'].lower()}-{label}.png')}")
            err = state(error_item)
            if err not in ("NULL", "UNDEF"):
                print(f"     rule error: {err}")
                call("PUT", f"/rest/items/{error_item}/state", "UNDEF", content_type="text/plain")
    finally:
        print("cleaning up the test copy:")
        remove(TEST_PREFIX, TEST_RULE_UID, test_sensors + [error_item])
    print("all test cases passed" if not failures else f"FAILED: {failures}")
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if mode == "plan":
        plan()
    elif mode == "apply":
        apply()
    elif mode == "test":
        test()
    elif mode == "remove":
        remove()
        remove(TEST_PREFIX, TEST_RULE_UID, test_extras())
    else:
        sys.exit(__doc__)
