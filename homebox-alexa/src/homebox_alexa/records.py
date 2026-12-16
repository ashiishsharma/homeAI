"""Plain records for what Homebox holds, as the api side sees it."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Place:
    """A Homebox location. Places nest: Kitchen › Refrigerator."""

    id: str
    name: str
    parent_id: str | None


@dataclass
class Item:
    """A Homebox item. Its unit lives in a custom field, loaded on demand."""

    id: str
    name: str
    quantity: float
    parent_id: str | None
