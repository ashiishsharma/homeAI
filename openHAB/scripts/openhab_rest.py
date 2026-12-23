"""Shared helper for the scripts in this folder: where openHAB is, its API token, and one call().

OPENHAB_URL (for example http://<openhab-host>:8080) and OPENHAB_TOKEN come from the environment,
or else from `export NAME=...` lines in ~/.zshrc. Neither value is ever printed, and neither may be
written into this folder: the repository is public.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request


def _from_zshrc(name: str) -> str | None:
    path = os.path.expanduser("~/.zshrc")
    if not os.path.exists(path):
        return None
    value = None
    with open(path) as f:
        for line in f:
            m = re.match(rf"\s*export\s+{name}=(.*)$", line)
            if m:
                value = m.group(1).strip().strip("\"'")
    return value


def setting(name: str) -> str:
    value = os.environ.get(name) or _from_zshrc(name)
    if not value:
        sys.exit(f"{name} is not set: export it, or add `export {name}=...` to ~/.zshrc")
    return value


BASE = setting("OPENHAB_URL").rstrip("/")
TOKEN = setting("OPENHAB_TOKEN")


def call(method: str, path: str, body=None, *, content_type: str = "application/json", timeout: float = 15):
    """Send one REST request. Returns (status, body): parsed JSON when the reply is JSON, else text."""
    if body is None:
        data = None
    elif content_type.startswith("text/"):
        data = str(body).encode()
    else:
        data = json.dumps(body).encode()
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={
            # Not "application/json, text/plain": openHAB 5.1 answers 400 to that on /items/{name}/state.
            "Accept": "*/*",
            "Content-Type": content_type,
            "Authorization": f"Bearer {TOKEN}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]
    if not raw:
        return status, None
    text = raw.decode("utf-8", "replace")
    try:
        return status, json.loads(text)
    except json.JSONDecodeError:
        return status, text
