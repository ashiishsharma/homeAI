"""The interaction model ships by a different route from the code.

It is pasted into the Alexa developer console by hand, so nothing at deploy
time checks that it matches what the handlers expect. These tests pin the
parts the code depends on. A mismatch otherwise surfaces only on the Echo,
as "Sorry, I didn't catch that", or as Alexa rejecting a response that
carries a Dialog directive the model doesn't support.
"""

import json
from pathlib import Path

MODEL_PATH = Path(__file__).resolve().parents[1] / "alexa" / "interaction-model.json"
MODEL = json.loads(MODEL_PATH.read_text())["interactionModel"]


def _by_name(items: list[dict], name: str) -> dict:
    matches = [item for item in items if item["name"] == name]
    assert len(matches) == 1, f"expected exactly one {name!r}"
    return matches[0]


def _chat_intent() -> dict:
    return _by_name(MODEL["languageModel"]["intents"], "ChatIntent")


def test_query_slot_accepts_a_bare_answer():
    """The slot sample "{query}" is what lets a follow-up be any sentence at
    all. Amazon allows a carrier-less SearchQuery utterance only here, as
    the answer to a slot elicitation."""
    slot = _by_name(_chat_intent()["slots"], "query")

    assert slot["type"] == "AMAZON.SearchQuery"
    assert "{query}" in slot.get("samples", [])


def test_intent_samples_keep_their_carrier_phrases():
    """At the intent level a bare "{query}" sample fails the model build:
    every SearchQuery sample utterance needs a carrier phrase."""
    samples = _chat_intent()["samples"]

    assert samples
    assert all(sample.strip() != "{query}" for sample in samples)


def test_dialog_model_covers_the_elicited_slot():
    """Dialog.ElicitSlot is an error unless the model has a dialog model for
    the intent. Auto-delegation stays off, so Alexa never prompts on its own:
    the code decides every turn."""
    dialog = MODEL["dialog"]
    intent = _by_name(dialog["intents"], "ChatIntent")
    slot = _by_name(intent["slots"], "query")

    assert dialog["delegationStrategy"] == "SKILL_RESPONSE"
    assert intent["delegationStrategy"] == "SKILL_RESPONSE"
    assert slot["type"] == "AMAZON.SearchQuery"

    prompt_ids = {prompt["id"] for prompt in MODEL["prompts"]}
    assert set(slot.get("prompts", {}).values()) <= prompt_ids


def test_code_and_model_agree_on_what_is_elicited():
    from advanced_home_ai.skill import CHAT_INTENT, QUERY_SLOT

    intent = _by_name(MODEL["dialog"]["intents"], CHAT_INTENT)
    _by_name(intent["slots"], QUERY_SLOT)
