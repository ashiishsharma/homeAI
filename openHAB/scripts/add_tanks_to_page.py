"""Show the water tanks on the Main UI page DefaultLayoutPage: picture, % filled and litres.

Each tank gets one new row in the block that holds its Distance card:
an oh-image-card for the PNG picture (full width on a phone, half on a wide screen) and two
oh-label-cards for the level and the litres. Card titles follow the page's existing style
(the item's name). The items come from the water-tanks rule (scripts/water_tanks.py).

Usage (from openHAB/): python3.14 scripts/add_tanks_to_page.py plan|apply|remove
apply saves the page as it was to out/DefaultLayoutPage.before-tanks.json (ignored by git).
remove takes the added rows out again.
"""

import copy
import json
import os
import sys

from openhab_rest import call

PAGE = "/rest/ui/components/ui:page/DefaultLayoutPage"
BACKUP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", "DefaultLayoutPage.before-tanks.json")

TANKS = [
    {"key": "Underground", "sensor": "ESP32LaserSensorAndAntennaDistance"},
    {"key": "Overhead", "sensor": "ESP32LaserSensorAndExtendedAntennaDistance"},
]


def card(component: str, item: str) -> dict:
    return {"component": component, "config": {"item": item, "title": item, "footer": item}}


def col(child: dict, width: str, medium: str) -> dict:
    return {"component": "oh-grid-col", "config": {"width": width, "medium": medium}, "slots": {"default": [child]}}


def tank_row(key: str) -> dict:
    return {
        "component": "oh-grid-row",
        "config": {},
        "slots": {
            "default": [
                col(card("oh-image-card", f"{key}TankPicture"), "100", "50"),
                col(card("oh-label-card", f"{key}TankLevel"), "50", "25"),
                col(card("oh-label-card", f"{key}TankWater"), "50", "25"),
            ]
        },
    }


def uses_item(node, name: str) -> bool:
    return f'"item": "{name}"' in json.dumps(node)


def is_tank_row(row: dict) -> bool:
    return row.get("component") == "oh-grid-row" and "TankPicture" in json.dumps(row)


def main(mode: str) -> None:
    status, page = call("GET", PAGE)
    if status != 200:
        sys.exit(f"GET page -> {status}: {page}")
    blocks = page["slots"]["default"]
    updated = copy.deepcopy(page)

    if mode == "remove":
        removed = 0
        for block in updated["slots"]["default"]:
            rows = block.get("slots", {}).get("default", [])
            keep = [r for r in rows if not is_tank_row(r)]
            removed += len(rows) - len(keep)
            block.setdefault("slots", {})["default"] = keep
        print("tank rows found:", removed)
        if removed:
            s, resp = call("PUT", PAGE, updated)
            print("PUT ->", s, "" if s == 200 else resp)
        return

    if "TankPicture" in json.dumps(blocks):
        sys.exit("The page already shows the tanks; nothing to do.")
    for t in TANKS:
        for suffix in ("TankPicture", "TankLevel", "TankWater"):
            name = t["key"] + suffix
            s, it = call("GET", f"/rest/items/{name}")
            print(f"  item {name}: {s} {it.get('type') if isinstance(it, dict) else it}")
            if s != 200:
                sys.exit("A tank item is missing; run scripts/water_tanks.py apply first.")
        found = [i for i, b in enumerate(blocks) if uses_item(b, t["sensor"])]
        if len(found) != 1:
            sys.exit(f"Expected one block with {t['sensor']}, found {found}; stopping.")
        i = found[0]
        updated["slots"]["default"][i]["slots"]["default"].append(tank_row(t["key"]))
        print(f"{t['key']}: new row added to block {i + 1} (the one with {t['sensor']})")

    if mode != "apply":
        return
    os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
    with open(BACKUP, "w") as f:
        json.dump(page, f, indent=2)
    print("backup:", os.path.normpath(BACKUP))
    s, resp = call("PUT", PAGE, updated)
    print("PUT ->", s, "" if s == 200 else resp)
    s, after = call("GET", PAGE)
    for t in TANKS:
        rows = [r for b in after["slots"]["default"] for r in b.get("slots", {}).get("default", []) if is_tank_row(r) and t["key"] in json.dumps(r)]
        print(f"{t['key']}: tank rows on the page now: {len(rows)}")


main(sys.argv[1] if len(sys.argv) > 1 else "plan")
