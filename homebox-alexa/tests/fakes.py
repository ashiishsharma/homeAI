"""An in-memory Homebox with the same public methods as HomeboxClient."""

from dataclasses import replace

from homebox_alexa.homebox import HomeboxUnavailable
from homebox_alexa.matching import same_name
from homebox_alexa.records import Item, Place


class FakeHomebox:
    def __init__(self) -> None:
        self.place_list: list[Place] = []
        self.item_map: dict[str, Item] = {}
        self.units: dict[str, str] = {}
        self.categories: dict[str, str] = {}
        # Every create, set and delete, in order.
        self.writes: list[tuple] = []
        # When true, every call raises HomeboxUnavailable.
        self.fail = False
        # Homebox failing partway through: after ``write_budget`` more
        # writes succeed, the next ``write_failures`` writes raise, then
        # writes work again. None means writes never fail this way.
        self.write_budget: int | None = None
        self.write_failures = 1
        self._next = 0

    # --- setup helpers (not recorded as writes) -------------------------

    def _new_id(self, prefix: str) -> str:
        self._next += 1
        return f"{prefix}-{self._next}"

    def add_place(self, name: str, parent_id: str | None = None, id_: str | None = None) -> str:
        place_id = id_ or self._new_id("place")
        self.place_list.append(Place(place_id, name, parent_id))
        return place_id

    def add_item(self, name: str, quantity: float, parent_id: str, unit: str = "") -> str:
        item_id = self._new_id("item")
        self.item_map[item_id] = Item(item_id, name, float(quantity), parent_id)
        if unit:
            self.units[item_id] = unit
        return item_id

    # --- assertion helpers ------------------------------------------------

    def item_named(self, name: str, place_id: str | None = None) -> Item | None:
        for item in self.item_map.values():
            if same_name(item.name, name) and (place_id is None or item.parent_id == place_id):
                return item
        return None

    def items_named(self, name: str) -> list[Item]:
        return [i for i in self.item_map.values() if same_name(i.name, name)]

    def place_named(self, name: str) -> Place | None:
        return next((p for p in self.place_list if same_name(p.name, name)), None)

    # --- the HomeboxClient interface --------------------------------------

    def _check(self) -> None:
        if self.fail:
            raise HomeboxUnavailable("Homebox is down (fake)")

    def _check_write(self) -> None:
        self._check()
        if self.write_budget is None:
            return
        if self.write_budget > 0:
            self.write_budget -= 1
            return
        if self.write_failures > 0:
            self.write_failures -= 1
            raise HomeboxUnavailable("Homebox went away mid-write (fake)")
        self.write_budget = None

    def places(self) -> list[Place]:
        self._check()
        return list(self.place_list)

    def items(self) -> list[Item]:
        self._check()
        return [replace(item) for item in self.item_map.values()]

    def unit_of(self, item_id: str) -> str:
        self._check()
        return self.units.get(item_id, "")

    def create_place(self, name: str, parent_id: str | None) -> str:
        self._check_write()
        place_id = self._new_id("place")
        self.place_list.append(Place(place_id, name, parent_id))
        self.writes.append(("create_place", name, parent_id))
        return place_id

    def create_item(
        self, name: str, quantity: float, parent_id: str, unit: str, category: str
    ) -> str:
        self._check_write()
        stored = name[:1].upper() + name[1:]
        item_id = self._new_id("item")
        self.item_map[item_id] = Item(item_id, stored, float(quantity), parent_id)
        if unit:
            self.units[item_id] = unit
        self.categories[item_id] = category
        self.writes.append(("create_item", stored, quantity, parent_id, unit, category))
        return item_id

    def set_quantity(self, item_id: str, quantity: float) -> None:
        self._check_write()
        self.item_map[item_id].quantity = float(quantity)
        self.writes.append(("set_quantity", item_id, quantity))

    def rename_item(self, item_id: str, name: str) -> None:
        self._check_write()
        stored = name[:1].upper() + name[1:]
        self.item_map[item_id].name = stored
        self.writes.append(("rename_item", item_id, stored))

    def delete(self, entity_id: str) -> None:
        self._check_write()
        self.item_map.pop(entity_id, None)
        self.place_list = [p for p in self.place_list if p.id != entity_id]
        self.writes.append(("delete", entity_id))


def household() -> FakeHomebox:
    """The household every engine and skill test starts from."""
    hb = FakeHomebox()
    hb.add_place("Kitchen", id_="kitchen")
    hb.add_place("Refrigerator", "kitchen", id_="fridge")
    hb.add_place("Pantry", "kitchen", id_="pantry")
    hb.add_place("Kitchen rack", "kitchen", id_="rack")
    hb.add_place("Bedroom", id_="bedroom")
    hb.add_place("Almirah", "bedroom", id_="bed-almirah")
    hb.add_place("Guest room", id_="guest")
    hb.add_place("Almirah", "guest", id_="guest-almirah")
    hb.add_place("Attic", id_="attic")
    hb.add_item("Milk", 2, "fridge", "packet")
    hb.add_item("Eggs", 6, "fridge")
    hb.add_item("Paneer", 0, "fridge")
    hb.add_item("Rice", 1, "pantry", "kg")
    hb.add_item("Drill", 1, "attic")
    return hb
