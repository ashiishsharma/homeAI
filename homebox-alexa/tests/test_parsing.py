"""Turning a sentence into items: the prompt, the schema and the checks."""

import json

import pytest

from homebox_alexa.deadline import Deadline
from homebox_alexa.llm_client import Completion
from homebox_alexa.parsing import (
    CATEGORIES,
    RESPONSE_FORMAT,
    build_messages,
    parse_sentence,
    read_reply,
)

TWO_ITEMS = json.dumps(
    {
        "items": [
            {
                "name": "milk",
                "quantity": 2,
                "unit": "packet",
                "place": "Refrigerator",
                "category": "Groceries",
                "all": False,
            },
            {
                "name": "eggs",
                "quantity": 6,
                "unit": "",
                "place": "Refrigerator",
                "category": "Groceries",
                "all": False,
            },
        ]
    }
)


def _item(**overrides) -> dict:
    item = {
        "name": "rice",
        "quantity": 1,
        "unit": "kg",
        "place": "",
        "category": "Groceries",
        "all": False,
    }
    item.update(overrides)
    return item


def test_system_prompt_is_stable_and_lists_places_sorted():
    first = build_messages("add", "x", ["Pantry", "Attic", "Pantry"])
    second = build_messages("remove", "y", ["Attic", "Pantry"])

    system = first[0]
    assert system["role"] == "system"
    assert system == second[0]
    text = system["content"]
    assert text.count("Attic") == 1 and text.count("Pantry") == 1
    assert text.index("Attic") < text.index("Pantry")


def test_user_message_carries_kind_and_sentence():
    users = [build_messages(kind, "the milk", [])[-1] for kind in ("add", "remove", "remove_all")]

    assert all(u["role"] == "user" and "the milk" in u["content"] for u in users)
    assert len({u["content"] for u in users}) == 3


def test_response_format_is_a_strict_schema():
    assert RESPONSE_FORMAT["type"] == "json_schema"
    schema = RESPONSE_FORMAT["json_schema"]["schema"]
    item = schema["properties"]["items"]["items"]

    assert item["required"] == ["name", "quantity", "unit", "place", "category", "all"]
    assert item["properties"]["category"]["enum"] == list(CATEGORIES)
    assert schema["additionalProperties"] is False
    assert item["additionalProperties"] is False


def test_categories_are_the_spec_list():
    assert CATEGORIES == ("Groceries", "Tools", "Clothes", "Jewellery", "Household", "Other")


def test_valid_reply_is_read():
    items = read_reply(TWO_ITEMS)

    assert [(i.name, i.quantity, i.unit, i.place) for i in items] == [
        ("milk", 2, "packet", "Refrigerator"),
        ("eggs", 6, "", "Refrigerator"),
    ]


def test_fenced_reply_is_read():
    assert len(read_reply(f"```json\n{TWO_ITEMS}\n```")) == 2


@pytest.mark.parametrize(
    "text",
    ["not json", '{"things": []}', '{"items": [{"quantity": 2}]}', '{"items": "milk"}'],
)
def test_off_schema_reply_is_rejected(text):
    assert read_reply(text) is None


def test_empty_items_is_valid():
    assert read_reply('{"items": []}') == []


def test_unknown_category_becomes_other():
    [item] = read_reply(json.dumps({"items": [_item(category="Spices")]}))

    assert item.category == "Other"


@pytest.mark.parametrize("quantity", [0, -1])
def test_non_positive_quantity_becomes_none(quantity):
    [item] = read_reply(json.dumps({"items": [_item(quantity=quantity)]}))

    assert item.quantity is None


class _Stub:
    def __init__(self, completion: Completion) -> None:
        self.completion = completion

    def complete(self, messages, response_format, deadline):
        return self.completion


def test_parse_sentence_reports_engine_and_failure():
    ok = parse_sentence(
        _Stub(Completion(text=TWO_ITEMS, routed_via="m")), "add", "s", [], Deadline(5)
    )
    assert ok["ok"] is True
    assert ok["routed_via"] == "m"
    assert [i["name"] for i in ok["items"]] == ["milk", "eggs"]
    assert isinstance(ok["model_seconds"], float)

    failed = parse_sentence(
        _Stub(Completion(failed=True, reason="HTTP 429: x")), "add", "s", [], Deadline(5)
    )
    assert failed["ok"] is False
    assert failed["reason"] == "HTTP 429: x"

    off = parse_sentence(_Stub(Completion(text="nonsense")), "add", "s", [], Deadline(5))
    assert off["ok"] is False
    assert off["reason"] == "off-schema"
