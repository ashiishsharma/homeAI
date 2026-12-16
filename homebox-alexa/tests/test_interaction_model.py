"""The interaction model ships by a different route from the code.

It is pasted into the Alexa developer console by hand, so nothing at deploy
time checks that it matches what the handlers expect. These tests pin the
parts the code depends on. A mismatch otherwise surfaces only on the Echo,
as "Sorry, I didn't catch that", or as Alexa rejecting a response that
carries a Dialog directive the model doesn't support.
"""

import json
import re
from pathlib import Path

import pytest

from homebox_alexa import openers
from homebox_alexa.skill import (
    ADD_INTENT,
    ANSWER_INTENT,
    CONTINUE_INTENT,
    FIND_INTENT,
    HANDLED_INTENTS,
    ITEM_SLOT,
    LIST_INTENT,
    PLACE_SLOT,
    TEXT_SLOT,
    UNDO_INTENT,
    USE_INTENT,
    USE_UP_INTENT,
)

MODEL_PATH = Path(__file__).resolve().parents[1] / "alexa" / "interaction-model.json"
MODEL = json.loads(MODEL_PATH.read_text())["interactionModel"]
INTENTS = MODEL["languageModel"]["intents"]
SLOT = re.compile(r"\{(\w+)\}")

# The intents opened by carrier phrases, the slot each one carries, and what
# the classifier must make of the same words heard as free text.
CARRIER_INTENTS = {
    ADD_INTENT: (TEXT_SLOT, openers.ADD),
    USE_INTENT: (TEXT_SLOT, openers.REMOVE),
    USE_UP_INTENT: (TEXT_SLOT, openers.REMOVE_ALL),
    LIST_INTENT: (PLACE_SLOT, openers.LIST),
    FIND_INTENT: (ITEM_SLOT, openers.FIND),
}


def _by_name(items: list[dict], name: str) -> dict:
    matches = [item for item in items if item["name"] == name]
    assert len(matches) == 1, f"expected exactly one {name!r}"
    return matches[0]


def _search_query_intents() -> list[dict]:
    return [
        intent
        for intent in INTENTS
        if any(slot["type"] == "AMAZON.SearchQuery" for slot in intent.get("slots", []))
    ]


def test_invocation_name_is_home_box():
    assert MODEL["languageModel"]["invocationName"] == "home box"


def test_answer_slot_accepts_a_bare_answer():
    """The slot sample "{text}" is what lets an answer be any sentence at
    all. Amazon allows a carrier-less SearchQuery utterance only here, as
    the answer to a slot elicitation."""
    slot = _by_name(_by_name(INTENTS, ANSWER_INTENT)["slots"], TEXT_SLOT)
    assert slot["type"] == "AMAZON.SearchQuery"
    assert "{text}" in slot.get("samples", [])


def test_intent_samples_keep_their_carrier_phrases():
    """At the intent level a bare "{slot}" sample fails the model build:
    every SearchQuery sample utterance needs a carrier phrase."""
    intents = _search_query_intents()
    assert {i["name"] for i in intents} == set(CARRIER_INTENTS) | {ANSWER_INTENT}
    for intent in intents:
        assert intent["samples"], intent["name"]
        for sample in intent["samples"]:
            assert not re.fullmatch(r"\s*\{\w+\}\s*", sample), (intent["name"], sample)


def test_search_query_slot_never_shares_an_utterance():
    for intent in _search_query_intents():
        for sample in intent["samples"]:
            assert len(SLOT.findall(sample)) == 1, (intent["name"], sample)


def test_samples_are_unique_across_intents():
    seen: dict[str, str] = {}
    for intent in INTENTS:
        for sample in intent.get("samples", []):
            assert sample not in seen, f"{sample!r} in {seen.get(sample)} and {intent['name']}"
            seen[sample] = intent["name"]


def test_dialog_model_covers_the_elicited_slot():
    """Dialog.ElicitSlot is an error unless the model has a dialog model for
    the intent. Auto-delegation stays off, so Alexa never prompts on its own:
    the code decides every turn."""
    dialog = MODEL["dialog"]
    intent = _by_name(dialog["intents"], ANSWER_INTENT)
    slot = _by_name(intent["slots"], TEXT_SLOT)

    assert dialog["delegationStrategy"] == "SKILL_RESPONSE"
    assert intent["delegationStrategy"] == "SKILL_RESPONSE"
    assert slot["type"] == "AMAZON.SearchQuery"
    assert slot["prompts"]["elicitation"] == "Elicit.Slot.AnswerIntent.text"
    prompt_ids = {prompt["id"] for prompt in MODEL["prompts"]}
    assert set(slot["prompts"].values()) <= prompt_ids


def test_code_and_model_agree():
    names = {intent["name"] for intent in INTENTS}
    custom = {name for name in names if not name.startswith("AMAZON.")}
    assert custom <= HANDLED_INTENTS
    assert HANDLED_INTENTS <= names
    for name in (UNDO_INTENT, CONTINUE_INTENT):
        assert name in names

    for name, (slot_name, _) in CARRIER_INTENTS.items():
        slots = _by_name(INTENTS, name)["slots"]
        assert [slot["name"] for slot in slots] == [slot_name], name
        for sample in _by_name(INTENTS, name)["samples"]:
            assert SLOT.findall(sample) == [slot_name], (name, sample)


@pytest.mark.parametrize("name", sorted(CARRIER_INTENTS))
def test_model_carriers_match_the_classifier(name):
    """A sentence means the same thing whether Alexa matched an intent or
    passed it through as an answer."""
    slot_name, kind = CARRIER_INTENTS[name]
    for sample in _by_name(INTENTS, name)["samples"]:
        heard = sample.replace("{" + slot_name + "}", "milk")
        assert openers.classify(heard)[0] == kind, (name, sample)


def test_every_opener_is_a_carrier():
    def carriers(name: str) -> set[str]:
        slot_name, _ = CARRIER_INTENTS[name]
        token = "{" + slot_name + "}"
        return {s.replace(token, "").strip() for s in _by_name(INTENTS, name)["samples"]}

    assert set(openers.ADD_OPENERS) <= carriers(ADD_INTENT)
    assert set(openers.REMOVE_OPENERS) <= carriers(USE_INTENT)
    assert set(openers.REMOVE_ALL_OPENERS) | set(openers.REMOVE_ALL_SUFFIXES) <= carriers(
        USE_UP_INTENT
    )
    assert set(openers.LIST_OPENERS) <= carriers(LIST_INTENT)
    assert set(openers.FIND_OPENERS) <= carriers(FIND_INTENT)


def test_every_example_phrase_is_a_sample():
    """The manifest's example phrases are what the store shows people, so
    each must reach the skill as an intent, not as a fallback."""
    manifest = json.loads((MODEL_PATH.parent / "skill-manifest.example.json").read_text())
    locales = manifest["manifest"]["publishingInformation"]["locales"]
    patterns = [
        re.compile("^" + SLOT.sub(".+", re.escape(sample).replace(r"\{", "{").replace(r"\}", "}")) + "$")
        for intent in INTENTS
        for sample in intent.get("samples", [])
    ]
    for locale in locales.values():
        for phrase in locale["examplePhrases"]:
            words = phrase.lower().removeprefix("alexa, ")
            if not words.startswith("ask home box "):
                continue
            said = words.removeprefix("ask home box ")
            assert any(p.match(said) for p in patterns), phrase
