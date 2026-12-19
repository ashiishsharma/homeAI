"""The Homebox v0.27.1 client, against its entities API."""

import json

import httpx
import pytest
import respx

from homebox_alexa.homebox import HomeboxClient, HomeboxUnavailable
from homebox_alexa.records import Item, Place

API = "http://hb.test/api/v1"
TYPES = [
    {"id": "t-loc", "name": "Location", "isLocation": True},
    {"id": "t-item", "name": "Item", "isLocation": False},
]


def _entity(id_, name, quantity=1, parent=None, is_location=False):
    return {
        "id": id_,
        "name": name,
        "quantity": quantity,
        "parent": {"id": parent, "name": "p"} if parent else None,
        "entityType": {"id": "t", "name": "x", "isLocation": is_location},
    }


def _mock_types_and_tags(tags=None):
    respx.get(f"{API}/entity-types").mock(return_value=httpx.Response(200, json=TYPES))
    respx.get(f"{API}/tags").mock(
        return_value=httpx.Response(200, json=tags if tags is not None else [])
    )


@respx.mock
def test_places_flattens_the_tree_with_parents(settings):
    respx.get(f"{API}/entities/tree").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "k",
                    "name": "Kitchen",
                    "type": "location",
                    "children": [
                        {"id": "f", "name": "Refrigerator", "type": "location", "children": []}
                    ],
                },
                {"id": "a", "name": "Attic", "type": "location", "children": []},
            ],
        )
    )

    places = HomeboxClient(settings).places()

    assert places == [
        Place("k", "Kitchen", None),
        Place("f", "Refrigerator", "k"),
        Place("a", "Attic", None),
    ]


@respx.mock
def test_items_skips_locations_and_reads_every_page(settings):
    pages = {
        "1": [_entity("k", "Kitchen", is_location=True), _entity("m", "Milk", 2, parent="k")],
        "2": [_entity("e", "Eggs", 6.5, parent="k")],
    }

    def page(request):
        number = request.url.params["page"]
        return httpx.Response(200, json={"items": pages[number], "page": int(number), "total": 3})

    route = respx.get(f"{API}/entities").mock(side_effect=page)

    items = HomeboxClient(settings).items()

    assert items == [Item("m", "Milk", 2.0, "k"), Item("e", "Eggs", 6.5, "k")]
    assert route.call_count == 2


@respx.mock
def test_unit_is_read_from_the_custom_field(settings):
    respx.get(f"{API}/entities/m").mock(
        return_value=httpx.Response(
            200,
            json={"id": "m", "fields": [{"name": "Unit", "type": "text", "textValue": "packet"}]},
        )
    )
    respx.get(f"{API}/entities/d").mock(
        return_value=httpx.Response(200, json={"id": "d", "fields": []})
    )

    client = HomeboxClient(settings)

    assert client.unit_of("m") == "packet"
    assert client.unit_of("d") == ""


@respx.mock
def test_create_item_sets_type_tag_parent_and_unit(settings):
    _mock_types_and_tags([{"id": "tag-g", "name": "Groceries"}])
    post = respx.post(f"{API}/entities").mock(
        return_value=httpx.Response(201, json={"id": "new", "name": "Milk", "description": ""})
    )
    put = respx.put(f"{API}/entities/new").mock(return_value=httpx.Response(200, json={}))

    new_id = HomeboxClient(settings).create_item("milk", 2, "f", "packet", "Groceries")

    assert new_id == "new"
    created = json.loads(post.calls.last.request.content)
    assert created == {
        "name": "Milk",
        "quantity": 2,
        "parentId": "f",
        "entityTypeId": "t-item",
        "tagIds": ["tag-g"],
    }
    updated = json.loads(put.calls.last.request.content)
    assert updated["fields"] == [{"type": "text", "name": "Unit", "textValue": "packet"}]
    assert (updated["id"], updated["parentId"], updated["tagIds"], updated["quantity"]) == (
        "new",
        "f",
        ["tag-g"],
        2,
    )
    assert updated["entityTypeId"] == "t-item"


@respx.mock
def test_create_item_without_unit_makes_no_put(settings):
    _mock_types_and_tags([{"id": "tag-g", "name": "Groceries"}])
    respx.post(f"{API}/entities").mock(return_value=httpx.Response(201, json={"id": "new"}))
    put = respx.put(url__regex=rf"{API}/entities/.*").mock(return_value=httpx.Response(200))

    HomeboxClient(settings).create_item("eggs", 6, "f", "", "Groceries")

    assert not put.called


@respx.mock
def test_failed_unit_write_removes_the_half_made_item(settings):
    """Otherwise an item would exist with the wrong unit and no undo record."""
    _mock_types_and_tags([{"id": "tag-g", "name": "Groceries"}])
    respx.post(f"{API}/entities").mock(return_value=httpx.Response(201, json={"id": "new"}))
    respx.put(f"{API}/entities/new").mock(return_value=httpx.Response(500))
    delete = respx.delete(f"{API}/entities/new").mock(return_value=httpx.Response(204))

    with pytest.raises(HomeboxUnavailable):
        HomeboxClient(settings).create_item("milk", 2, "f", "packet", "Groceries")

    assert delete.called


def _tags_over_time(*lists):
    """GET /tags answering each call with the next list: the tags as Homebox
    holds them at that moment."""
    respx.get(f"{API}/entity-types").mock(return_value=httpx.Response(200, json=TYPES))
    return respx.get(f"{API}/tags").mock(
        side_effect=[httpx.Response(200, json=tags) for tags in lists]
    )


@respx.mock
def test_missing_tag_is_created_once(settings):
    tools = {"id": "tag-t", "name": "Tools"}
    _tags_over_time([], [tools])
    tag_post = respx.post(f"{API}/tags").mock(return_value=httpx.Response(201, json=tools))
    create = respx.post(f"{API}/entities").mock(
        return_value=httpx.Response(201, json={"id": "new"})
    )
    client = HomeboxClient(settings)

    client.create_item("drill", 1, "a", "", "Tools")
    client.create_item("saw", 1, "a", "", "Tools")

    assert tag_post.call_count == 1
    assert json.loads(tag_post.calls.last.request.content) == {"name": "Tools"}
    assert [json.loads(c.request.content)["tagIds"] for c in create.calls] == [["tag-t"]] * 2


@respx.mock
def test_a_tag_deleted_in_the_web_ui_is_made_again_not_reused(settings):
    # Homebox refuses an item carrying a tag it no longer has, so a
    # remembered id would fail every new item in that category.
    _tags_over_time([{"id": "tag-old", "name": "Groceries"}], [])
    respx.post(f"{API}/tags").mock(
        return_value=httpx.Response(201, json={"id": "tag-new", "name": "Groceries"})
    )
    create = respx.post(f"{API}/entities").mock(
        return_value=httpx.Response(201, json={"id": "new"})
    )
    client = HomeboxClient(settings)

    client.create_item("milk", 1, "a", "", "Groceries")
    client.create_item("eggs", 6, "a", "", "Groceries")

    tag_ids = [json.loads(c.request.content)["tagIds"] for c in create.calls]
    assert tag_ids == [["tag-old"], ["tag-new"]]


@respx.mock
def test_a_tag_made_in_the_web_ui_meanwhile_is_used_not_duplicated(settings):
    groceries = {"id": "tag-g", "name": "Groceries"}
    _tags_over_time([groceries], [groceries, {"id": "tag-t", "name": "tools"}])
    tag_post = respx.post(f"{API}/tags")
    create = respx.post(f"{API}/entities").mock(
        return_value=httpx.Response(201, json={"id": "new"})
    )
    client = HomeboxClient(settings)

    client.create_item("milk", 1, "a", "", "Groceries")
    client.create_item("drill", 1, "a", "", "Tools")

    assert not tag_post.called
    assert json.loads(create.calls.last.request.content)["tagIds"] == ["tag-t"]


@respx.mock
def test_set_quantity_patches_only_quantity(settings):
    patch = respx.patch(f"{API}/entities/m").mock(return_value=httpx.Response(200, json={}))

    HomeboxClient(settings).set_quantity("m", 0)

    assert json.loads(patch.calls.last.request.content) == {"id": "m", "quantity": 0}


@respx.mock
def test_create_place_uses_the_location_type(settings):
    _mock_types_and_tags()
    post = respx.post(f"{API}/entities").mock(return_value=httpx.Response(201, json={"id": "l"}))

    assert HomeboxClient(settings).create_place("Loft", None) == "l"

    assert json.loads(post.calls.last.request.content) == {"name": "Loft", "entityTypeId": "t-loc"}


@respx.mock
def test_delete(settings):
    route = respx.delete(f"{API}/entities/m").mock(return_value=httpx.Response(204))

    HomeboxClient(settings).delete("m")

    assert route.called


@respx.mock
def test_bearer_key_is_sent(settings):
    route = respx.get(f"{API}/entities/tree").mock(return_value=httpx.Response(200, json=[]))

    HomeboxClient(settings).places()

    assert route.calls.last.request.headers["authorization"] == "Bearer hb_test"


@respx.mock
def test_unreachable_raises(settings):
    respx.get(f"{API}/entities/tree").mock(side_effect=httpx.ConnectError("refused"))

    with pytest.raises(HomeboxUnavailable):
        HomeboxClient(settings).places()


@pytest.mark.parametrize("status", [401, 500])
@respx.mock
def test_http_error_raises(settings, status):
    respx.get(f"{API}/entities/tree").mock(return_value=httpx.Response(status))

    with pytest.raises(HomeboxUnavailable):
        HomeboxClient(settings).places()


@respx.mock
def test_deleting_something_already_gone_is_not_an_error(settings):
    """Undo and rollback can be retried after a failure; a 404 means done."""
    respx.delete(f"{API}/entities/gone").mock(return_value=httpx.Response(404))
    respx.delete(f"{API}/entities/broken").mock(return_value=httpx.Response(500))
    client = HomeboxClient(settings)

    client.delete("gone")
    with pytest.raises(HomeboxUnavailable):
        client.delete("broken")


# An item as GET /entities/{id} returns it, with fields set in the web UI.
FULL = {
    "id": "c",
    "name": "Chilli",
    "description": "",
    "quantity": 100,
    "notes": "from the market",
    "purchasePrice": 40,
    "purchaseFrom": "Sabzi mandi",
    "purchaseDate": "2026-12-01T00:00:00Z",
    "insured": False,
    "archived": False,
    "assetId": "000-001",
    "serialNumber": "",
    "modelNumber": "",
    "manufacturer": "",
    "lifetimeWarranty": False,
    "warrantyExpires": "0001-01-01T00:00:00Z",
    "warrantyDetails": "",
    "soldTo": "",
    "soldPrice": 0,
    "soldNotes": "",
    "soldDate": "0001-01-01T00:00:00Z",
    "syncChildEntityLocations": False,
    "fields": [
        {
            "id": "f1",
            "type": "text",
            "name": "Unit",
            "textValue": "g",
            "numberValue": 0,
            "booleanValue": False,
        }
    ],
    "tags": [{"id": "t1", "name": "Groceries"}],
    "parent": {"id": "fridge", "name": "Refrigerator"},
    "location": {"id": "fridge", "name": "Refrigerator"},
    "entityType": {"id": "item-type", "isLocation": False},
    "attachments": [{"id": "a1"}],
    "createdAt": "x",
    "updatedAt": "y",
    "children": [],
    "imageId": "",
    "thumbnailId": "",
    "itemCount": 0,
    "totalPrice": 0,
}
# repo.EntityUpdate in v0.27.1's swagger: everything a PUT may carry.
UPDATE_KEYS = {
    "archived",
    "assetId",
    "description",
    "entityTypeId",
    "fields",
    "id",
    "insured",
    "lifetimeWarranty",
    "locationId",
    "manufacturer",
    "modelNumber",
    "name",
    "notes",
    "parentId",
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
    "tagIds",
    "warrantyDetails",
    "warrantyExpires",
}


@respx.mock
def test_rename_item_writes_back_every_field_with_only_the_name_changed(settings):
    """PUT clears what it isn't sent, so the item is written back whole."""
    respx.get(f"{API}/entities/c").mock(return_value=httpx.Response(200, json=FULL))
    put = respx.put(f"{API}/entities/c").mock(return_value=httpx.Response(200, json={}))

    HomeboxClient(settings).rename_item("c", "Green chilli")

    body = json.loads(put.calls.last.request.content)
    assert set(body) <= UPDATE_KEYS
    assert body["name"] == "Green chilli"
    assert body["tagIds"] == ["t1"]
    assert body["parentId"] == "fridge"
    assert body["entityTypeId"] == "item-type"
    assert body["fields"] == FULL["fields"]
    for key in (
        "id",
        "quantity",
        "notes",
        "purchasePrice",
        "purchaseFrom",
        "purchaseDate",
        "assetId",
        "warrantyExpires",
        "soldDate",
    ):
        assert body[key] == FULL[key]


@respx.mock
def test_rename_item_failure_is_unavailable(settings):
    respx.get(f"{API}/entities/c").mock(return_value=httpx.Response(200, json=FULL))
    respx.put(f"{API}/entities/c").mock(return_value=httpx.Response(500))

    with pytest.raises(HomeboxUnavailable):
        HomeboxClient(settings).rename_item("c", "green chilli")


@pytest.mark.parametrize("read_back", [None, {}, {"id": "other", "quantity": 1}])
@respx.mock
def test_rename_item_never_puts_without_the_item_read_back_whole(settings, read_back):
    # A PUT of less than the whole item would clear what it isn't sent.
    respx.get(f"{API}/entities/c").mock(return_value=httpx.Response(200, json=read_back))
    put = respx.put(f"{API}/entities/c").mock(return_value=httpx.Response(200, json={}))

    with pytest.raises(HomeboxUnavailable):
        HomeboxClient(settings).rename_item("c", "Green chilli")
    assert put.call_count == 0


@respx.mock
def test_rename_item_writes_the_name_as_given(settings):
    # Undo puts a name back exactly, "iPad charger" included.
    respx.get(f"{API}/entities/c").mock(return_value=httpx.Response(200, json=FULL))
    put = respx.put(f"{API}/entities/c").mock(return_value=httpx.Response(200, json={}))

    HomeboxClient(settings).rename_item("c", "iPad charger")

    assert json.loads(put.calls.last.request.content)["name"] == "iPad charger"
