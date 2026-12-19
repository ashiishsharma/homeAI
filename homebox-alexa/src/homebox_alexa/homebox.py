"""Client for Homebox v0.27.1's entities API.

Since v0.26 Homebox has one "entities" API for both items and places
(locations): ``/api/v1/entities``, with ``/entities/tree`` for the place
hierarchy. Things worth knowing, all from v0.27.1's swagger:

- An item's place is its ``parentId``.
- ``POST /entities`` cannot set custom fields, so an item's unit (the
  custom text field "Unit") is written by a follow-up ``PUT``.
- ``PUT`` replaces the whole entity: fields it omits are cleared. It is sent
  for an item this client has just created, or to rename one, and then only
  after reading the item back whole (``rename_item``): the same round trip
  the web UI makes. ``PATCH`` can't change a name.
- Every quantity change uses ``PATCH {id, quantity}``, which touches
  nothing else -- so notes or prices added in the web UI survive.
- API keys (``hb_...``) expire after 30 days unless created with an explicit
  ``expiresAt``.

Every failure -- unreachable, timed out, any HTTP error -- is raised as
``HomeboxUnavailable`` so the skill can say "I can't reach the inventory".
"""

import logging

import httpx

from .config import Settings
from .records import Item, Place

log = logging.getLogger(__name__)

_PAGE_SIZE = 500
UNIT_FIELD = "Unit"
# What an item read back (repo.EntityOut) and a PUT (repo.EntityUpdate) share
# in v0.27.1's swagger, copied as they are. tags, parent and entityType are
# read as objects and written as ids.
_UPDATE_KEYS = (
    "archived",
    "assetId",
    "description",
    "fields",
    "id",
    "insured",
    "lifetimeWarranty",
    "locationId",
    "manufacturer",
    "modelNumber",
    "name",
    "notes",
    "purchaseDate",
    "purchaseFrom",
    "purchasePrice",
    "quantity",
    "serialNumber",
    "soldDate",
    "soldNotes",
    "soldPrice",
    "soldTo",
    "syncChildEntityLocations",
    "warrantyDetails",
    "warrantyExpires",
)


class HomeboxUnavailable(Exception):
    """Homebox couldn't be reached, or refused the request."""


class HomeboxClient:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(
            base_url=settings.homebox_url, timeout=settings.homebox_timeout_s
        )
        self._auth = {"Authorization": f"Bearer {settings.homebox_api_key}"}
        # (location type id, item type id), fetched once.
        self._types: tuple[str, str] | None = None

    # --- plumbing ----------------------------------------------------------

    def _request(
        self, method: str, path: str, ok: tuple[int, ...] = (), **kwargs
    ) -> httpx.Response:
        try:
            resp = self._client.request(method, f"/api/v1{path}", headers=self._auth, **kwargs)
        except httpx.HTTPError as exc:
            raise HomeboxUnavailable(f"{type(exc).__name__}: {exc}") from exc
        if resp.status_code >= 400 and resp.status_code not in ok:
            hint = ": check HOMEBOX_API_KEY" if resp.status_code == 401 else ""
            raise HomeboxUnavailable(f"HTTP {resp.status_code} on {method} {path}{hint}")
        return resp

    def _json(self, method: str, path: str, **kwargs):
        resp = self._request(method, path, **kwargs)
        try:
            return resp.json()
        except ValueError as exc:
            raise HomeboxUnavailable(f"non-JSON reply to {method} {path}") from exc

    def _entity_types(self) -> tuple[str, str]:
        if self._types is None:
            types = self._json("GET", "/entity-types") or []

            def pick(is_location: bool, preferred: str) -> str | None:
                matching = [t for t in types if bool(t.get("isLocation")) == is_location]
                named = [t for t in matching if t.get("name", "").lower() == preferred]
                chosen = (named or matching or [None])[0]
                return chosen["id"] if chosen else None

            location, item = pick(True, "location"), pick(False, "item")
            if not location or not item:
                raise HomeboxUnavailable("Homebox has no location or item entity type")
            self._types = (location, item)
        return self._types

    def _tag_id(self, name: str) -> str:
        """The category tag's id, created if Homebox has none by that name.

        Read afresh for every new item, never remembered: a tag deleted in
        the web UI would otherwise be sent again, and Homebox refuses an item
        carrying a tag it no longer has.
        """
        key = name.lower()
        for tag in self._json("GET", "/tags") or []:
            if str(tag.get("name") or "").lower() == key:
                return tag["id"]
        return self._json("POST", "/tags", json={"name": name})["id"]

    # --- reads -------------------------------------------------------------

    def places(self) -> list[Place]:
        found: list[Place] = []

        def walk(nodes: list[dict], parent_id: str | None) -> None:
            for node in nodes or []:
                if node.get("type") not in (None, "location"):
                    continue
                found.append(Place(node["id"], node.get("name", ""), parent_id))
                walk(node.get("children") or [], node["id"])

        walk(self._json("GET", "/entities/tree"), None)
        return found

    def items(self) -> list[Item]:
        found: list[Item] = []
        seen = 0
        page = 1
        while True:
            data = self._json(
                "GET", "/entities", params={"page": page, "pageSize": _PAGE_SIZE}
            ) or {}
            batch = data.get("items") or []
            for entity in batch:
                if (entity.get("entityType") or {}).get("isLocation"):
                    continue
                found.append(
                    Item(
                        entity["id"],
                        entity.get("name", ""),
                        float(entity.get("quantity") or 0),
                        (entity.get("parent") or {}).get("id"),
                    )
                )
            seen += len(batch)
            if not batch or seen >= int(data.get("total") or 0):
                return found
            page += 1

    def unit_of(self, item_id: str) -> str:
        entity = self._json("GET", f"/entities/{item_id}") or {}
        for field in entity.get("fields") or []:
            if (field.get("name") or "").lower() == UNIT_FIELD.lower():
                return field.get("textValue") or ""
        return ""

    # --- writes ------------------------------------------------------------

    def create_place(self, name: str, parent_id: str | None) -> str:
        location_type, _ = self._entity_types()
        body = {"name": name, "entityTypeId": location_type}
        if parent_id:
            body["parentId"] = parent_id
        return self._json("POST", "/entities", json=body)["id"]

    def create_item(
        self, name: str, quantity: float, parent_id: str, unit: str, category: str
    ) -> str:
        _, item_type = self._entity_types()
        tag = self._tag_id(category)
        stored = name[:1].upper() + name[1:]
        created = self._json(
            "POST",
            "/entities",
            json={
                "name": stored,
                "quantity": quantity,
                "parentId": parent_id,
                "entityTypeId": item_type,
                "tagIds": [tag],
            },
        )
        item_id = created["id"]
        if not unit:
            return item_id

        try:
            self._request(
                "PUT",
                f"/entities/{item_id}",
                json={
                    "id": item_id,
                    "name": created.get("name") or stored,
                    "description": created.get("description") or "",
                    "quantity": quantity,
                    "parentId": parent_id,
                    "entityTypeId": item_type,
                    "tagIds": [tag],
                    "fields": [{"type": "text", "name": UNIT_FIELD, "textValue": unit}],
                },
            )
        except HomeboxUnavailable:
            # An item without its unit would read back wrongly, and nothing
            # would record it for undo. Take it away again, best effort.
            try:
                self.delete(item_id)
            except HomeboxUnavailable:
                log.error("item %s was created without its unit and could not be removed", item_id)
            raise
        return item_id

    def set_quantity(self, item_id: str, quantity: float) -> None:
        self._request("PATCH", f"/entities/{item_id}", json={"id": item_id, "quantity": quantity})

    def rename_item(self, item_id: str, name: str) -> None:
        """Give an item a new name and change nothing else.

        PATCH can't set a name and PUT clears every field it isn't sent, so
        the item is read whole and written back with only its name changed:
        notes, prices, its unit and its tags as set in the web UI survive.
        Anything less than the item read back whole is never written, since
        a PUT of it would clear the rest. The name is written as given.
        """
        entity = self._json("GET", f"/entities/{item_id}")
        if not isinstance(entity, dict) or entity.get("id") != item_id or "quantity" not in entity:
            raise HomeboxUnavailable(f"item {item_id} was not read back whole; not renamed")
        body = {key: entity[key] for key in _UPDATE_KEYS if key in entity}
        if entity.get("tags") is not None:
            body["tagIds"] = [tag["id"] for tag in entity["tags"] if tag.get("id")]
        if (entity.get("parent") or {}).get("id"):
            body["parentId"] = entity["parent"]["id"]
        if (entity.get("entityType") or {}).get("id"):
            body["entityTypeId"] = entity["entityType"]["id"]
        body["id"] = item_id
        body["name"] = name
        self._request("PUT", f"/entities/{item_id}", json=body)

    def delete(self, entity_id: str) -> None:
        # Undo and rollback are retried after a failure, and the first try
        # may have got through: something already gone is deleted.
        self._request("DELETE", f"/entities/{entity_id}", ok=(404,))
