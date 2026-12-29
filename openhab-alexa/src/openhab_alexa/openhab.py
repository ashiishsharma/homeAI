"""openHAB's REST API: the devices tagged for Alexa, and commands to them."""

from dataclasses import dataclass
from urllib.parse import quote

import httpx

from .config import Settings

# Only on/off is in scope, so only Switch items are devices.
SWITCH = "Switch"


class OpenHABUnavailable(Exception):
    """openHAB couldn't be reached, refused the call, or answered nonsense.

    The message names what went wrong (a status code or an exception class)
    and never the token, because callers log it.
    """


@dataclass(frozen=True)
class Device:
    item: str  # openHAB's item name, e.g. ESP32HomeGeyserSwitch
    name: str  # what it's called aloud, e.g. Home Geyser
    state: str  # openHAB's state: ON, OFF, NULL, UNDEF


def _spoken_name(item: dict) -> str:
    """The metadata's ``config.name`` first: the household's labels are bare
    item names, and the names the official skill used live there."""
    config = ((item.get("metadata") or {}).get("alexa") or {}).get("config") or {}
    for candidate in (config.get("name"), item.get("label"), item.get("name")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


class OpenHABClient:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(
            base_url=settings.openhab_url.rstrip("/"),
            timeout=settings.openhab_timeout_s,
            headers={
                "Authorization": f"Bearer {settings.openhab_token}",
                # openHAB 5.1 answers 400 to /state with
                # "application/json, text/plain"; */* is always accepted.
                "Accept": "*/*",
            },
        )

    def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise OpenHABUnavailable(f"{method} {path}: {type(exc).__name__}") from None
        if not response.is_success:
            raise OpenHABUnavailable(f"{method} {path}: HTTP {response.status_code}")
        return response

    def devices(self) -> list[Device]:
        """Every Switch item with Alexa metadata, in openHAB's order."""
        response = self._send("GET", "/rest/items", params={"metadata": "alexa"})
        try:
            items = response.json()
        except ValueError:
            raise OpenHABUnavailable("GET /rest/items: not JSON") from None
        if not isinstance(items, list):
            raise OpenHABUnavailable("GET /rest/items: not a list")

        devices = []
        for item in items:
            if not isinstance(item, dict) or item.get("type") != SWITCH:
                continue
            if "alexa" not in (item.get("metadata") or {}):
                continue
            devices.append(
                Device(item=item["name"], name=_spoken_name(item), state=str(item.get("state")))
            )
        return devices

    def command(self, item: str, command: str) -> None:
        """Send ON or OFF. openHAB accepts it before the device acts on it."""
        self._send(
            "POST",
            f"/rest/items/{quote(item, safe='')}",
            content=command.encode(),
            headers={"Content-Type": "text/plain"},
        )
