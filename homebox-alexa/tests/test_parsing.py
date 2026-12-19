"""Reading a sentence: the prompt, the reading schema and the checks."""

import json

import pytest

from homebox_alexa.deadline import Deadline
from homebox_alexa.llm_client import Completion
from homebox_alexa.parsing import (
    CATEGORIES,
    INTENTS,
    RESPONSE_FORMAT,
    build_messages,
    read_reply,
    read_sentence,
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


def _reading(*requests: dict, answer: str = "", places: list | None = None) -> str:
    return json.dumps({"answer": answer, "places": places or [], "requests": list(requests)})


def _request(intent: str, *items: dict, target: str = "") -> dict:
    return {"intent": intent, "items": list(items), "target": target}


TWO_REQUESTS = _reading(
    _request("use", _item(name="milk", quantity=None, unit="", all=True)),
    _request("add", _item(name="milk", quantity=2, unit="packet", place="Refrigerator")),
)


def test_system_prompt_is_stable_and_lists_places_then_items():
    a = build_messages("x", "Anything else?", ["Pantry", "Attic", "Pantry"], ["Rice", "Curd"])
    b = build_messages("y", "Where?", ["Attic", "Pantry"], ["Curd", "Rice", "Rice"])

    assert a[0]["role"] == "system"
    assert a[0] == b[0]
    system = a[0]["content"]
    assert "Attic; Pantry." in system
    assert "Curd; Rice." in system
    assert system.index("Attic; Pantry") < system.index("Curd; Rice")


def test_empty_household_says_none_yet():
    system = build_messages("x", "Anything else?", [], [])[0]["content"]
    assert system.count("(none yet)") == 2


def test_user_message_carries_the_question_and_the_sentence():
    user = build_messages("the fridge", "Where are you keeping the milk?", [], [])[1]
    assert user == {
        "role": "user",
        "content": 'The assistant asked: "Where are you keeping the milk?"\nThey said: "the fridge"',
    }


def test_response_format_is_a_strict_reading_schema():
    spec = RESPONSE_FORMAT["json_schema"]
    schema = spec["schema"]
    assert RESPONSE_FORMAT["type"] == "json_schema"
    assert spec["name"] == "home_box_reading"
    assert spec["strict"] is True
    assert set(schema["required"]) == {"answer", "places", "requests"}
    assert schema["additionalProperties"] is False
    request = schema["properties"]["requests"]["items"]
    assert request["additionalProperties"] is False
    assert set(request["required"]) == {"intent", "items", "target"}
    assert request["properties"]["intent"]["enum"] == list(INTENTS)
    placed = schema["properties"]["places"]["items"]
    assert set(placed["required"]) == {"item", "place"}


def test_intents_are_the_spec_list():
    assert INTENTS == ("add", "use", "list", "find", "rename", "undo", "done", "help", "other")


def test_categories_are_the_spec_list():
    assert CATEGORIES == ("Groceries", "Tools", "Clothes", "Jewellery", "Household", "Other")


def test_a_reading_with_two_requests_is_read():
    reading = read_reply(TWO_REQUESTS)

    assert [r.intent for r in reading.requests] == ["use", "add"]
    assert reading.requests[0].items[0].all is True
    assert reading.requests[1].items[0].quantity == 2
    assert reading.answer == ""


def test_fenced_reading_is_read():
    reading = read_reply(f"```json\n{TWO_REQUESTS}\n```")
    assert len(reading.requests) == 2


def test_an_unknown_intent_becomes_other():
    reading = read_reply(_reading(_request("Weather")))
    assert reading.requests[0].intent == "other"


def test_intent_case_is_ignored():
    assert read_reply(_reading(_request("List", target="kitchen"))).requests[0].intent == "list"


def test_an_answer_and_per_item_places_are_read():
    reading = read_reply(
        _reading(answer="Refrigerator", places=[{"item": "milk", "place": "Refrigerator"}])
    )
    assert reading.answer == "Refrigerator"
    assert (reading.places[0].item, reading.places[0].place) == ("milk", "Refrigerator")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        '{"items": []}',
        '{"answer": 3, "places": [], "requests": []}',
        '{"answer": "", "places": [], "requests": "milk"}',
        '{"answer": "", "places": [], "requests": [{"intent": "add", "items": [{"quantity": 2}]}]}',
    ],
)
def test_off_schema_reading_is_rejected(text):
    assert read_reply(text) is None


def test_a_nameless_item_is_dropped_not_the_reading():
    # qwen2.5:7b read "all of it" as the rice, plus an item with no name.
    reading = read_reply(
        _reading(
            _request(
                "use",
                _item(quantity=None, unit="", all=True),
                _item(name="", quantity=None, unit=""),
            )
        )
    )
    assert [i.name for i in reading.requests[0].items] == ["rice"]


def test_an_empty_reading_is_valid():
    reading = read_reply(_reading())
    assert (reading.answer, reading.places, reading.requests) == ("", [], [])


def test_unknown_category_becomes_other():
    reading = read_reply(_reading(_request("add", _item(category="Spices"))))
    assert reading.requests[0].items[0].category == "Other"


@pytest.mark.parametrize("quantity", [0, -1])
def test_non_positive_quantity_becomes_none(quantity):
    reading = read_reply(_reading(_request("add", _item(quantity=quantity))))
    assert reading.requests[0].items[0].quantity is None


class _Stub:
    def __init__(self, completion: Completion) -> None:
        self.completion = completion
        self.messages = None

    def complete(self, messages, response_format, deadline):
        self.messages = messages
        return self.completion


def test_read_sentence_reports_the_reading_and_failures():
    stub = _Stub(Completion(text=TWO_REQUESTS, routed_via="m"))
    ok = read_sentence(stub, "s", "Anything else?", ["Pantry"], ["Rice"], Deadline(5))
    assert ok["ok"] is True
    assert ok["routed_via"] == "m"
    assert [r["intent"] for r in ok["reading"]["requests"]] == ["use", "add"]
    assert isinstance(ok["model_seconds"], float)
    assert "Rice" in stub.messages[0]["content"]
    assert '"Anything else?"' in stub.messages[1]["content"]

    failed = read_sentence(
        _Stub(Completion(failed=True, reason="HTTP 429: x")), "s", "", [], [], Deadline(5)
    )
    assert failed["ok"] is False
    assert failed["reason"] == "HTTP 429: x"
    assert failed["reading"] == {}

    off = read_sentence(_Stub(Completion(text="nonsense")), "s", "", [], [], Deadline(5))
    assert off["ok"] is False
    assert off["reason"] == "off-schema"


def test_rename_is_a_known_intent_in_the_schema_and_prompt():
    assert "rename" in INTENTS
    request = RESPONSE_FORMAT["json_schema"]["schema"]["properties"]["requests"]["items"]
    assert "rename" in request["properties"]["intent"]["enum"]
    system = build_messages("x", "", [], [])[0]["content"]
    assert "- rename:" in system
    # One plain line and no example: qwen2.5:7b is swayed by examples.
    line = next(row for row in system.splitlines() if row.startswith("- rename:"))
    assert '"' not in line
    assert "rename" not in system.split("Examples")[1]


def test_a_rename_reading_keeps_its_item_and_new_name():
    reply = json.dumps(
        {
            "answer": "",
            "places": [],
            "requests": [
                {"intent": "rename", "items": [_item(name="chilli")], "target": "green chilli"}
            ],
        }
    )
    reading = read_reply(reply)
    assert reading.requests[0].intent == "rename"
    assert reading.requests[0].items[0].name == "chilli"
    assert reading.requests[0].target == "green chilli"
