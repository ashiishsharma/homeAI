"""The interaction model ships by a different route from the code.

It is pasted into the Alexa developer console by hand, so nothing at deploy
time checks that it matches what the handlers expect. These tests pin the
parts the code depends on. A mismatch otherwise surfaces only on the Echo.
"""

import json
import re
from pathlib import Path

from openhab_alexa.skill import BUILT_IN_INTENTS, CUSTOM_INTENTS, DEVICE_SLOT, DEVICE_TYPE

ALEXA = Path(__file__).resolve().parents[1] / "alexa"
MODEL = json.loads((ALEXA / "interaction-model.json").read_text())["interactionModel"]
LANGUAGE = MODEL["languageModel"]
INTENTS = LANGUAGE["intents"]
SLOT = re.compile(r"\{(\w+)\}")
INVOCATION = "home switch"


def _custom() -> list[dict]:
    return [i for i in INTENTS if not i["name"].startswith("AMAZON.")]


def test_invocation_name():
    assert LANGUAGE["invocationName"] == INVOCATION


def test_code_and_model_agree():
    names = {i["name"] for i in INTENTS}
    assert {i["name"] for i in _custom()} == CUSTOM_INTENTS
    assert BUILT_IN_INTENTS <= names


def test_each_custom_intent_carries_the_device_slot():
    for intent in _custom():
        assert intent["slots"] == [{"name": DEVICE_SLOT, "type": DEVICE_TYPE}], intent["name"]
        assert intent["samples"], intent["name"]
        for sample in intent["samples"]:
            assert SLOT.findall(sample) == [DEVICE_SLOT], (intent["name"], sample)


def test_samples_are_plain_lowercase_words():
    for intent in INTENTS:
        for sample in intent.get("samples", []):
            assert re.fullmatch(r"[a-z' {}]+", sample), (intent["name"], sample)
            assert sample == " ".join(sample.split()), (intent["name"], sample)


def test_samples_are_unique_across_intents():
    seen: dict[str, str] = {}
    for intent in INTENTS:
        for sample in intent.get("samples", []):
            assert sample not in seen, f"{sample!r} in {seen.get(sample)} and {intent['name']}"
            seen[sample] = intent["name"]


def test_device_type_lists_names_and_synonyms():
    types = {t["name"]: t for t in LANGUAGE["types"]}
    values = types[DEVICE_TYPE]["values"]
    assert values
    for value in values:
        assert value["name"]["value"] == value["name"]["value"].lower()


def test_no_dialog_model():
    """The code never elicits a slot, so there is nothing to build first."""
    assert "dialog" not in MODEL
    assert "prompts" not in MODEL


def test_every_example_phrase_is_a_sample():
    """The manifest's example phrases must reach the skill as an intent."""
    manifest = json.loads((ALEXA / "skill-manifest.example.json").read_text())
    locales = manifest["manifest"]["publishingInformation"]["locales"]
    patterns = [
        re.compile("^" + SLOT.sub(".+", sample) + "$")
        for intent in INTENTS
        for sample in intent.get("samples", [])
    ]
    for locale in locales.values():
        for phrase in locale["examplePhrases"]:
            words = phrase.lower().rstrip(".?").removeprefix("alexa, ")
            if not words.startswith(f"ask {INVOCATION} "):
                assert words == f"open {INVOCATION}", phrase
                continue
            said = words.removeprefix(f"ask {INVOCATION} ")
            # Alexa may drop the connecting word ("to", "if", "whether") or keep it.
            candidates = {said} | {said.removeprefix(word) for word in ("to ", "if ", "whether ")}
            assert any(p.match(c) for p in patterns for c in candidates), phrase


def test_status_questions_match_with_the_connecting_word_dropped():
    """ "ask home switch if the geyser is on" may arrive as "the geyser is on".

    Without these samples its nearest neighbours are "turn the {device} on" and
    "put the {device} on", so a status question could switch the geyser on.
    """
    status = next(i for i in INTENTS if i["name"] == "StatusIntent")["samples"]
    for sample in (
        "{device} is on",
        "the {device} is on",
        "{device} is off",
        "the {device} is off",
    ):
        assert sample in status, sample
