"""Add a Home Geyser block to the Main UI page DefaultLayoutPage, copied from the Drive Way Light block.

Applied once on 2026-12-23 and kept for the record; running it again finds the block and stops.
Usage (from openHAB/): python3.14 scripts/add_geyser.py plan|apply
The page as it was before is saved to out/DefaultLayoutPage.backup.json (ignored by git).
"""

import copy
import json
import os
import re
import sys

from openhab_rest import call

PAGE = "/rest/ui/components/ui:page/DefaultLayoutPage"
BACKUP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", "DefaultLayoutPage.backup.json")

# Whole-string replacements only: item names and the card titles that spell them.
MAP = {
    "ESP32ACRelayX1LightSwitch": "ESP32HomeGeyserSwitch",
    "ESP32ACRelayX1LightSwitchStatus": "ESP32HomeGeyserStatus",
    "ESP32ACRelayX1LightSwitchWifiName": "ESP32HomeGeyserWifiName",
    "ESP32ACRelayX1LightSwitchWiFiName": "ESP32HomeGeyserWiFiName",
    "ESP32ACRelayX1LightSwitchWifiSignalStrength": "ESP32HomeGeyserWifiSignalStrength",
    "ESP32ACRelayX1LightSwitchWiFiSignalStrength": "ESP32HomeGeyserWiFiSignalStrength",
    "ESP32ACRelayX1LightSwitchIPAddress": "ESP32HomeGeyserIPAddress",
}


def swap(node):
    if isinstance(node, dict):
        return {k: swap(v) for k, v in node.items()}
    if isinstance(node, list):
        return [swap(v) for v in node]
    if isinstance(node, str):
        return MAP.get(node, node)
    return node


def items_in(node, out):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "item" and isinstance(v, str):
                out.append(v)
            items_in(v, out)
    elif isinstance(node, list):
        for v in node:
            items_in(v, out)
    return out


def main(mode: str) -> None:
    status, page = call("GET", PAGE)
    if status != 200:
        sys.exit(f"GET page -> {status}: {page}")
    blocks = page["slots"]["default"]
    if any("ESP32HomeGeyser" in json.dumps(b) for b in blocks):
        sys.exit("The page already has a geyser block; nothing to do.")
    source = blocks[0]
    if items_in(source, [])[:1] != ["ESP32ACRelayX1LightSwitch"]:
        sys.exit("Block 1 is not the Drive Way Light block; stopping.")

    new = swap(copy.deepcopy(source))
    left = re.findall(r'"([^"]*ESP32ACRelayX1[^"]*)"', json.dumps(new))
    if left:
        sys.exit(f"Unmapped drive-way strings left in the copy: {left}")
    for name in items_in(new, []):
        s, it = call("GET", f"/rest/items/{name}")
        print(f"  item {name}: {s} {it.get('type') if isinstance(it, dict) else it}")
        if s != 200:
            sys.exit("A geyser item is missing; stopping.")

    print("new block items:", items_in(new, []))
    print("blocks before:", len(blocks), "| inserting at position 2")

    if mode != "apply":
        return
    os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
    if not os.path.exists(BACKUP):
        with open(BACKUP, "w") as f:
            json.dump(page, f, indent=2)
    print("backup:", os.path.normpath(BACKUP))
    updated = copy.deepcopy(page)
    updated["slots"]["default"].insert(1, new)
    s, resp = call("PUT", PAGE, updated)
    print("PUT ->", s, "" if s == 200 else resp)
    s, after = call("GET", PAGE)
    order = [items_in(b, [])[0] for b in after["slots"]["default"]]
    print("blocks after:", len(order), "| first item of each:", order)


main(sys.argv[1] if len(sys.argv) > 1 else "plan")
