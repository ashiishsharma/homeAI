"""End-to-end turn tests: real ask-sdk dispatch over fake Redis and a fake Homebox.

Every sentence but a control word goes to the model, so every such turn here
has a stand-in worker answering with a reading. The expected speech is the
stage-1 speech: the engine behind the reading is unchanged.
"""

import json
import time

import pytest

import homebox_alexa.skill as skill_module
from envelopes import Session, item, reading, request, worker_replies
from homebox_alexa.jobs import QUEUE_KEY
from homebox_alexa.skill import (
    ANYTHING_ELSE,
    BUSY,
    CAUGHT_NOTHING,
    COULD_NOT,
    FINISH_FIRST,
    HANDLED_INTENTS,
    LEFT_OUT,
    NEXT_ADD,
    NEXT_REMOVE,
    NO_ITEMS,
    NOT_SAVED,
    NOTHING_WAITING,
    ONE_MOMENT,
    OPENINGS,
    OTHER,
    REPROMPT,
    STILL_WORKING,
    UNCLEAR,
    UNREACHABLE,
    WELCOME,
    _unsaved_note,
    build_skill,
)
from homebox_alexa.skill import QUESTION as QUESTION_KEY
from homebox_alexa.skill import SAID as SAID_KEY

PLACE_NAMES = [
    "Almirah",
    "Attic",
    "Bedroom",
    "Bedroom Almirah",
    "Guest room",
    "Guest room Almirah",
    "Kitchen",
    "Kitchen rack",
    "Pantry",
    "Refrigerator",
]
ITEM_NAMES = ["Drill", "Eggs", "Milk", "Paneer", "Rice"]


@pytest.fixture
def skill(settings, store, hb):
    return build_skill(settings, store, hb)


@pytest.fixture
def session(skill):
    s = Session(skill)
    s.launch()
    return s


def with_worker(store, result, turn_fn, delay_s=0.0):
    """Run one turn while a stand-in worker answers its job."""
    thread, seen = worker_replies(store, result, delay_s)
    turn = turn_fn()
    thread.join(3)
    return turn, seen


def queued(store) -> int:
    return store._redis.llen(QUEUE_KEY)


def add(*items):
    return reading(request("add", *items))


def use(*items):
    return reading(request("use", *items))


# --- the asynchronous path ----------------------------------------------------


def test_launch_welcomes_and_listens(skill):
    turn = Session(skill).launch()
    assert turn.speech == WELCOME
    assert turn.listens
    assert not turn.ends_session
    assert turn.attributes["asked"] == REPROMPT
    assert turn.attributes["saved_count"] == 0


def test_result_inside_first_wait_is_spoken_same_turn(session, store, hb):
    turn, _ = with_worker(
        store,
        add(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    assert "Saved" in turn.speech
    assert "in the refrigerator" in turn.speech
    assert turn.speech.endswith(NEXT_ADD)
    assert turn.listens
    assert session.attributes["pending_job"] is None
    assert hb.item_named("butter", "fridge") is not None


def test_late_result_defers_then_continue_collects(session, store, hb):
    thread, _ = worker_replies(store, add(item("butter", 1, place="fridge")), delay_s=0.5)
    turn = session.answer("I bought butter in the fridge")
    assert turn.speech == STILL_WORKING
    assert not turn.listens
    assert not turn.ends_session
    assert session.attributes["pending_job"]

    thread.join(3)
    turn = session.intent("ContinueIntent")
    assert "Saved" in turn.speech
    assert turn.listens
    assert session.attributes["pending_job"] is None
    assert hb.item_named("butter", "fridge") is not None


def test_continue_with_nothing_pending(session):
    turn = session.intent("ContinueIntent")
    assert turn.speech == NOTHING_WAITING
    assert turn.listens
    assert session.answer("continue").speech == NOTHING_WAITING
    assert session.intent("AMAZON.YesIntent").speech == NOTHING_WAITING


def test_new_add_while_pending_is_refused_not_superseded(session, store, hb):
    thread, _ = worker_replies(store, add(item("butter", 1, place="fridge")), delay_s=0.5)
    session.answer("I bought butter in the fridge")
    job = session.attributes["pending_job"]

    for turn in (
        session.answer("I bought jam in the pantry"),
        session.intent("AddIntent", text="jam in the pantry"),
    ):
        assert turn.speech == BUSY
        assert not turn.listens
        assert session.attributes["pending_job"] == job
    assert queued(store) == 0

    thread.join(3)
    turn = session.intent("ContinueIntent")
    assert "Saved" in turn.speech
    assert hb.item_named("butter", "fridge") is not None
    assert hb.item_named("jam") is None


def test_only_control_words_answer_while_a_job_is_pending(session, store):
    thread, _ = worker_replies(store, add(item("butter", 1, place="fridge")), delay_s=0.6)
    session.answer("I bought butter in the fridge")
    job = session.attributes["pending_job"]

    for turn in (
        session.answer("where is the drill"),
        session.intent("FindIntent", item="the drill"),
        session.intent("ListPlaceIntent", place="the fridge"),
    ):
        assert turn.speech == BUSY
        assert not turn.listens
    assert queued(store) == 0

    undo = session.answer("undo that")
    assert undo.speech.startswith("There's nothing to undo.")
    assert session.attributes["pending_job"] == job

    thread.join(3)
    assert "Saved" in session.intent("ContinueIntent").speech


def test_model_failure_says_could_not(session, store, hb):
    turn, _ = with_worker(
        store,
        {"ok": False, "reading": {}, "reason": "timeout"},
        lambda: session.answer("I bought butter"),
    )
    assert turn.speech == COULD_NOT
    assert turn.listens
    assert session.attributes["pending_job"] is None
    assert hb.writes == []


def test_no_items_in_the_result_says_so(session, store, hb):
    turn, _ = with_worker(store, add(), lambda: session.answer("I bought something"))
    assert turn.speech == NO_ITEMS
    assert turn.listens
    assert hb.writes == []


def test_job_carries_places_items_and_what_was_asked(session, store):
    _, seen = with_worker(
        store,
        add(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    assert seen[0].sentence == "I bought butter in the fridge"
    assert seen[0].places == PLACE_NAMES
    assert seen[0].items == ITEM_NAMES
    assert seen[0].asked == REPROMPT

    _, seen = with_worker(store, add(item("jam", 1, place="pantry")), lambda: session.answer("jam"))
    assert seen[0].asked == NEXT_ADD
    assert "Butter" in seen[0].items
    assert seen[0].items == sorted(set(seen[0].items))


def test_the_last_question_goes_with_the_next_sentence(session, store):
    with_worker(store, use(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    _, seen = with_worker(store, use(item("milk", 1)), lambda: session.answer("a packet of milk"))
    assert (seen[0].sentence, seen[0].asked) == ("a packet of milk", NEXT_REMOVE)

    with_worker(
        store, reading(request("find", target="drill")), lambda: session.answer("the drill?")
    )
    _, seen = with_worker(store, add(item("jam", 1, "jar")), lambda: session.answer("a jar of jam"))
    assert seen[0].asked == ANYTHING_ELSE


@pytest.mark.parametrize(
    "intent_name, slot, value, sent",
    [
        ("AddIntent", "text", "butter in the fridge", "I put away butter in the fridge"),
        ("UseIntent", "text", "two eggs", "I used two eggs"),
        ("UseUpIntent", "text", "the milk", "I finished the milk"),
        ("ListPlaceIntent", "place", "the fridge", "what's in the fridge"),
        ("FindIntent", "item", "the drill", "where is the drill"),
    ],
)
def test_one_shot_intents_rebuild_their_sentence(session, store, intent_name, slot, value, sent):
    _, seen = with_worker(
        store, reading(request("other")), lambda: session.intent(intent_name, **{slot: value})
    )
    assert seen[0].sentence == sent
    assert OPENINGS[intent_name] == (slot, sent[: -len(value) - 1])


def test_a_one_shot_without_a_launch_goes_through_the_model(skill, store):
    turn, seen = with_worker(
        store,
        reading(request("find", target="drill")),
        lambda: Session(skill).intent("FindIntent", item="the drill"),
    )
    assert seen[0].asked == REPROMPT
    assert turn.speech == f"The drill is in the attic. {ANYTHING_ELSE}"


def test_one_shot_with_an_empty_slot_is_unclear(session, store):
    turn = session.intent("FindIntent")
    assert turn.speech == UNCLEAR
    assert queued(store) == 0


# --- free wording -----------------------------------------------------------------


def test_what_all_i_have_in_my_kitchen_lists_it(session, store):
    turn, seen = with_worker(
        store,
        reading(request("list", target="my kitchen")),
        lambda: session.answer("what all I have in my kitchen"),
    )
    assert seen[0].sentence == "what all I have in my kitchen"
    assert turn.speech.startswith("In the kitchen:")


def test_free_worded_answer_goes_through_the_model(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("got some butter"))
    turn, seen = with_worker(
        store, reading(answer="Refrigerator"), lambda: session.answer("in the fridge I think")
    )
    assert seen[0].asked == "Where are you keeping the butter?"
    assert turn.speech.startswith("Saved 1 butter, in the refrigerator.")
    assert hb.item_named("butter", "fridge") is not None


def test_a_place_for_each_item_answers_where(session, store, hb):
    with_worker(
        store,
        add(item("butter", 1), item("jam", 1, "jar")),
        lambda: session.answer("got butter and a jar of jam"),
    )
    turn, _ = with_worker(
        store,
        reading(places=[("butter", "Refrigerator"), ("jam", "Pantry")]),
        lambda: session.answer("butter in the fridge, jam in the pantry"),
    )
    assert hb.item_named("butter", "fridge") is not None
    assert hb.item_named("jam", "pantry") is not None
    assert turn.speech.endswith(NEXT_ADD)
    assert session.attributes["question"] is None


def test_answer_without_a_question_is_ignored(session, store, hb):
    turn, _ = with_worker(
        store, reading(answer="Refrigerator"), lambda: session.answer("the fridge")
    )
    assert turn.speech == UNCLEAR
    assert hb.writes == []


def test_new_add_while_a_question_waits_is_finish_this_first(session, store):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("got butter"))
    turn, _ = with_worker(store, add(item("jam", 1)), lambda: session.answer("and jam"))
    assert turn.speech == f"{FINISH_FIRST} Where are you keeping the butter?"
    assert session.attributes["question"]["type"] == "where"


def test_other_says_what_it_can_do(session, store):
    turn, _ = with_worker(
        store, reading(request("other")), lambda: session.answer("what's the weather")
    )
    assert turn.speech == f"{OTHER} {REPROMPT}"
    assert turn.listens


def test_other_while_a_question_waits_asks_it_again(session, store):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("got butter"))
    turn, _ = with_worker(
        store, reading(request("other")), lambda: session.answer("what's the weather")
    )
    assert turn.speech == f"{CAUGHT_NOTHING} Where are you keeping the butter?"


@pytest.mark.parametrize(
    "bad",
    [
        request("add"),
        request("use", item("")),
        request("find", target=""),
        request("list", target=""),
        {"intent": "dance", "items": [], "target": ""},
        "add milk",
    ],
    ids=["add-no-items", "use-nameless", "find-no-target", "list-no-target", "unknown", "junk"],
)
def test_malformed_requests_never_crash(session, store, hb, bad):
    turn, _ = with_worker(store, reading(bad), lambda: session.answer("hmm"))
    assert turn.listens
    assert hb.writes == []


def test_one_moment_only_when_the_model_is_slow(session, store, monkeypatch, settings):
    sent = []
    monkeypatch.setattr(skill_module.progressive, "send", lambda hi, speech: sent.append(speech))
    settings.progressive_response = True
    settings.first_wait_s = 1.0

    with_worker(
        store, reading(request("find", target="drill")), lambda: session.answer("where's my drill")
    )
    assert sent == []

    settings.progressive_after_s = 0.1
    turn, _ = with_worker(
        store,
        reading(request("find", target="drill")),
        lambda: session.answer("drill?"),
        delay_s=0.4,
    )
    assert sent == [ONE_MOMENT]
    assert turn.speech.startswith("The drill is in the attic.")


# --- several requests in one sentence -----------------------------------------------


def _milk_finished_and_bought(session, store):
    return with_worker(
        store,
        reading(
            request("use", item("milk", all_=True)),
            request("add", item("milk", 2, "packet", "fridge")),
        ),
        lambda: session.answer("I finished the milk and bought two new packets in the fridge"),
    )[0]


def test_two_requests_in_one_sentence(session, store, hb):
    turn = _milk_finished_and_bought(session, store)
    assert turn.speech == (
        "There's no milk left. It was in the refrigerator. "
        f"Milk is now 2 packets, in the refrigerator. {NEXT_ADD}"
    )
    assert hb.item_named("milk", "fridge").quantity == 2
    assert session.attributes["saved_count"] == 2


def test_undo_takes_back_the_whole_sentence(session, store, hb):
    hb.item_named("milk").quantity = 3
    _milk_finished_and_bought(session, store)
    assert hb.item_named("milk").quantity == 2

    turn = session.answer("undo that")
    assert hb.item_named("milk").quantity == 3
    assert turn.speech == f"Undone. Milk is back to 3 packets. {ANYTHING_ELSE}"
    assert session.attributes["saved_count"] == 0


def test_undo_first_then_a_new_request_in_one_sentence(session, store, hb):
    with_worker(store, use(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    turn, _ = with_worker(
        store,
        reading(request("undo"), request("use", item("eggs", 3))),
        lambda: session.answer("no wait, undo that, I used three eggs"),
    )
    assert hb.item_named("eggs").quantity == 3
    assert turn.speech.startswith("Undone. Eggs is back to 6.")
    assert turn.speech.endswith(NEXT_REMOVE)


def test_a_question_in_the_second_request_waits_and_the_rest_follows(session, store, hb):
    turn, _ = with_worker(
        store,
        reading(
            request("add", item("butter", 1, place="fridge")),
            request("add", item("jam", 1, "jar")),
            request("find", target="drill"),
        ),
        lambda: session.answer("butter in the fridge, a jar of jam, and where's my drill"),
    )
    assert turn.speech == "Saved 1 butter, in the refrigerator. Where are you keeping the jam?"
    assert session.attributes["question"]["prompt"] == "Where are you keeping the jam?"
    assert len(session.attributes["queued"]) == 1

    turn, _ = with_worker(store, reading(answer="Pantry"), lambda: session.answer("pantry"))
    assert turn.speech == (
        f"Saved 1 jar of jam, in the pantry. The drill is in the attic. {NEXT_ADD}"
    )
    assert session.attributes["queued"] == []
    assert session.attributes["question"] is None


def test_undo_after_a_queued_sentence_takes_back_all_of_it(session, store, hb):
    with_worker(
        store,
        reading(
            request("add", item("butter", 1, place="fridge")),
            request("add", item("jam", 1, "jar")),
        ),
        lambda: session.answer("butter in the fridge and a jar of jam"),
    )
    with_worker(store, reading(answer="Pantry"), lambda: session.answer("pantry"))
    assert hb.item_named("jam", "pantry") is not None

    session.intent("UndoIntent")
    assert hb.item_named("butter") is None
    assert hb.item_named("jam") is None


def test_restated_answer_is_not_saved_twice(session, store, hb):
    with_worker(store, add(item("butter", 2)), lambda: session.answer("two butter"))
    turn, _ = with_worker(
        store,
        reading(request("add", item("butter", 2, place="fridge")), answer="Refrigerator"),
        lambda: session.answer("put the two butter in the fridge"),
    )
    assert hb.item_named("butter", "fridge").quantity == 2
    assert len(hb.items_named("butter")) == 1
    assert turn.speech == f"Saved 2 butter, in the refrigerator. {NEXT_ADD}"


def test_new_request_in_an_answer_runs_after(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("butter"))
    turn, _ = with_worker(
        store,
        reading(request("add", item("bread", 1, place="kitchen rack")), answer="Refrigerator"),
        lambda: session.answer("the fridge, and I also got bread for the rack"),
    )
    assert hb.item_named("butter", "fridge") is not None
    assert hb.item_named("bread", "rack") is not None
    assert turn.speech.startswith("Saved 1 butter, in the refrigerator. Saved 1 bread")


@pytest.mark.parametrize("how", ["queued", "with-the-answer"])
def test_undo_after_a_listing_question_takes_back_only_this_sentence(session, store, hb, how):
    with_worker(
        store,
        add(item("butter", 1, place="fridge")),
        lambda: session.answer("I put butter in the fridge"),
    )
    listing = request("list", target="almirah")
    jam = request("add", item("jam", 1, "jar", "pantry"))
    if how == "queued":
        first, answer = reading(listing, jam), reading(answer="the bedroom almirah")
    else:
        first, answer = reading(listing), reading(jam, answer="the bedroom almirah")
    turn, _ = with_worker(store, first, lambda: session.answer("what's in the almirah"))
    assert turn.speech == "The bedroom almirah or the guest room almirah?"
    with_worker(store, answer, lambda: session.answer("the bedroom one"))
    assert hb.item_named("jam", "pantry") is not None

    turn = session.answer("undo that")
    assert hb.item_named("jam") is None
    assert hb.item_named("butter", "fridge") is not None
    assert turn.speech.startswith("Undone. I've taken out the jam.")


def test_every_aside_is_answered_and_an_add_is_not_dropped_silently(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    prompt = "Where are you keeping the butter?"

    turn, _ = with_worker(
        store,
        reading(
            request("find", target="drill"),
            request("add", item("bread", 1, place="kitchen rack")),
        ),
        lambda: session.answer("where's my drill, and I got bread for the rack"),
    )
    assert turn.speech == f"The drill is in the attic. {FINISH_FIRST} {prompt}"

    turn, _ = with_worker(
        store,
        reading(request("find", target="drill"), request("find", target="eggs")),
        lambda: session.answer("where's my drill and the eggs"),
    )
    assert turn.speech == (
        f"The drill is in the attic. You have 6 eggs, in the refrigerator. {prompt}"
    )
    assert hb.writes == []
    assert session.attributes["question"]["prompt"] == prompt


def test_no_with_more_requests_drops_the_question_and_runs_the_rest(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    turn, _ = with_worker(
        store,
        reading(request("add", item("bread", 1, place="kitchen rack")), answer="no"),
        lambda: session.answer("no, leave the butter, but I got bread for the rack"),
    )
    assert turn.speech == f"{LEFT_OUT} Saved 1 bread, in the kitchen rack. {NEXT_ADD}"
    assert hb.item_named("bread", "rack") is not None
    assert hb.item_named("butter") is None
    assert session.attributes["question"] is None


def test_yes_with_more_requests_keeps_them_for_after_the_question(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    prompt = "Where are you keeping the butter?"
    turn, _ = with_worker(
        store,
        reading(request("find", target="drill"), answer="yes"),
        lambda: session.answer("yes, and where's my drill"),
    )
    assert turn.speech == prompt
    assert len(session.attributes["queued"]) == 1

    turn, _ = with_worker(
        store, reading(answer="Refrigerator"), lambda: session.answer("the fridge")
    )
    assert turn.speech == (
        f"Saved 1 butter, in the refrigerator. The drill is in the attic. {NEXT_ADD}"
    )


def test_homebox_down_on_the_second_request_keeps_the_first(session, store, hb):
    hb.write_budget = 1  # the butter is written, the jam is not
    turn, _ = with_worker(
        store,
        reading(
            request("add", item("butter", 1, place="fridge")),
            request("add", item("jam", 1, "jar", "pantry")),
        ),
        lambda: session.answer("butter in the fridge and jam in the pantry"),
    )
    assert turn.speech == (
        f"Saved 1 butter, in the refrigerator. {UNREACHABLE} The rest wasn't saved."
    )
    assert turn.listens
    assert hb.item_named("jam") is None
    assert session.attributes["undo"]

    session.intent("UndoIntent")
    assert hb.item_named("butter") is None


def _question_then_queued(session, store):
    with_worker(
        store,
        reading(request("add", item("jam", 1)), request("add", item("butter", 1, place="fridge"))),
        lambda: session.answer("a jar of jam and butter in the fridge"),
    )
    assert session.attributes["question"] is not None
    assert len(session.attributes["queued"]) == 1


@pytest.mark.parametrize("ender", ["stop", "undo that", "no"])
def test_ending_with_requests_queued_drops_them(session, store, hb, ender):
    _question_then_queued(session, store)
    turn = session.answer(ender)
    if ender == "stop":
        assert turn.speech == f"{NOT_SAVED} Bye."
        assert turn.ends_session
    else:
        assert turn.speech == f"{LEFT_OUT} {REPROMPT}"
        assert session.attributes["question"] is None
        assert session.attributes["queued"] == []
    assert hb.writes == []


def test_a_queued_request_alone_still_counts_as_unsaved(session, store):
    _question_then_queued(session, store)
    session.attributes["question"] = None  # as if only the queue were left
    assert NOT_SAVED in session.answer("stop").speech


def test_walk_away_note_names_what_is_still_unsaved(skill, session, store, hb):
    with_worker(
        store,
        reading(
            request("add", item("butter", 1, place="fridge")),
            request("add", item("jam", 1, "jar")),
            request("find", target="drill"),
        ),
        lambda: session.answer("butter in the fridge, a jar of jam, and where's my drill"),
    )
    session.end()

    later = Session(skill)
    turn = later.launch()
    assert turn.speech == (
        "Home Box here. Your last one wasn't saved: jam. Where are you keeping the jam?"
    )
    assert len(later.attributes["queued"]) == 1

    turn, _ = with_worker(store, reading(answer="Pantry"), lambda: later.answer("the pantry"))
    assert "The drill is in the attic." in turn.speech
    assert hb.item_named("jam", "pantry") is not None


def test_session_attributes_stay_small_with_queued_requests(session, store):
    with_worker(
        store,
        reading(
            request("add", item("butter", 1), item("jam", 2, "jar"), item("bread", 1, "loaf")),
            request("add", item("rice", 1, "kilo", "pantry"), item("ghee", 1, "jar", "pantry")),
            request("use", item("eggs", 2), item("milk", 1, "packet")),
            request("find", target="drill"),
        ),
        lambda: session.answer("a long sentence"),
    )
    assert session.attributes["question"]["type"] == "where"
    assert len(session.attributes["queued"]) == 3
    assert len(json.dumps(session.attributes)) < 4000


# --- the stories --------------------------------------------------------------


def test_add_story_one_by_one(session, store, hb):
    turn, _ = with_worker(
        store,
        add(item("butter", 1), item("jam", 2, "jar")),
        lambda: session.answer("I bought butter and two jars of jam"),
    )
    assert turn.speech == "Where are you keeping the butter and jam?"
    assert turn.listens

    turn, _ = with_worker(
        store, reading(answer="Refrigerator"), lambda: session.answer("The fridge")
    )
    assert turn.speech == f"Saved 1 butter and 2 jars of jam, in the refrigerator. {NEXT_ADD}"
    assert hb.item_named("jam", "fridge").quantity == 2

    turn, seen = with_worker(
        store,
        add(item("rice", 1, "kilo", "pantry")),
        lambda: session.answer("a kilo of rice in the pantry"),
    )
    assert seen[0].asked == NEXT_ADD
    assert turn.speech == f"Rice is now 2 kilos, in the pantry. {NEXT_ADD}"

    turn = session.answer("That's all")
    assert turn.speech == "Saved 3 items. Bye."
    assert turn.ends_session


def test_use_up_story(session, store, hb):
    turn, seen = with_worker(
        store,
        use(item("milk", None, all_=True)),
        lambda: session.intent("UseUpIntent", text="the milk"),
    )
    assert seen[0].sentence == "I finished the milk"
    assert hb.item_named("milk").quantity == 0
    assert turn.speech == f"There's no milk left. It was in the refrigerator. {NEXT_REMOVE}"


def test_list_story_via_intent_and_via_free_text(session, store):
    turn, _ = with_worker(
        store,
        reading(request("list", target="the fridge")),
        lambda: session.intent("ListPlaceIntent", place="the fridge"),
    )
    assert turn.speech == (
        "In the refrigerator: 6 eggs and 2 packets of milk. "
        f"You've run out of paneer. {ANYTHING_ELSE}"
    )
    assert turn.listens
    assert session.attributes["asked"] == ANYTHING_ELSE
    again, _ = with_worker(
        store,
        reading(request("list", target="Refrigerator")),
        lambda: session.answer("what all items are available in the refrigerator"),
    )
    assert again.speech == turn.speech


def test_list_of_an_ambiguous_place_asks_which(session, store):
    turn, _ = with_worker(
        store,
        reading(request("list", target="almirah")),
        lambda: session.answer("what's in the almirah"),
    )
    assert turn.speech == "The bedroom almirah or the guest room almirah?"
    assert turn.listens
    turn, _ = with_worker(
        store,
        reading(answer="the guest room almirah"),
        lambda: session.answer("the guest room one"),
    )
    assert turn.speech == f"There's nothing recorded in the guest room almirah. {ANYTHING_ELSE}"
    assert session.attributes["question"] is None


def test_find_story(session, store):
    def find(target, said):
        turn, _ = with_worker(store, reading(request("find", target=target)), said)
        return turn.speech

    assert find("drill", lambda: session.intent("FindIntent", item="the drill")) == (
        f"The drill is in the attic. {ANYTHING_ELSE}"
    )
    assert find("paneer", lambda: session.answer("where is the paneer")).startswith(
        "There's no paneer left. It was in the refrigerator."
    )
    assert find("ghee", lambda: session.answer("do we have ghee")).startswith(
        "I don't have any ghee recorded."
    )
    assert find("eggs", lambda: session.answer("eggs")).startswith(
        "You have 6 eggs, in the refrigerator."
    )


# --- follow-up answers ----------------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        lambda s: s.answer("I put them in the fridge"),
        lambda s: s.intent("AddIntent", text="them in the fridge"),
    ],
    ids=["answer-text", "add-intent-slot"],
)
def test_where_answer_with_add_opener_is_taken_as_the_place(session, store, hb, reply):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    assert session.attributes["question"]["type"] == "where"

    turn, seen = with_worker(store, reading(answer="Refrigerator"), lambda: reply(session))
    assert seen[0].asked == "Where are you keeping the butter?"
    assert hb.item_named("butter", "fridge") is not None
    assert "in the refrigerator" in turn.speech
    assert session.attributes["question"] is None
    assert queued(store) == 0


def test_same_place_across_turns(session, store, hb):
    with_worker(
        store,
        add(item("butter", 1, place="kitchen rack")),
        lambda: session.answer("I put butter on the kitchen rack"),
    )
    turn, _ = with_worker(store, add(item("jam", 1)), lambda: session.answer("I bought jam"))
    assert turn.speech == "Where are you keeping the jam?"
    turn, _ = with_worker(store, reading(answer="same place"), lambda: session.answer("same place"))
    assert hb.item_named("jam", "rack") is not None
    assert "in the kitchen rack" in turn.speech


@pytest.mark.parametrize(
    "reply",
    [lambda s: s.intent("AMAZON.YesIntent"), lambda s: s.answer("yes")],
    ids=["yes-intent", "yes-text"],
)
def test_unknown_place_yes_via_yes_intent_and_via_text(session, store, hb, reply):
    turn, _ = with_worker(
        store,
        add(item("suitcase", 1, place="loft", category="Household")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    assert turn.speech == "I don't have a place called the loft. Should I add it?"

    turn = reply(session)
    loft = hb.place_named("loft")
    assert loft is not None
    assert hb.item_named("suitcase", loft.id) is not None
    assert "in the loft" in turn.speech
    assert queued(store) == 0


def test_worded_yes_to_a_new_place_goes_through_the_model(session, store, hb):
    with_worker(
        store,
        add(item("suitcase", 1, place="loft")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    turn, _ = with_worker(store, reading(answer="yes"), lambda: session.answer("yes please add it"))
    assert hb.place_named("loft") is not None
    assert "in the loft" in turn.speech


def test_unknown_place_no_asks_where_instead(session, store, hb):
    with_worker(
        store,
        add(item("suitcase", 1, place="loft")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    turn = session.intent("AMAZON.NoIntent")
    assert turn.speech == "Where should the suitcase go, then?"
    assert hb.place_named("loft") is None
    with_worker(store, reading(answer="Attic"), lambda: session.answer("the attic"))
    assert hb.item_named("suitcase", "attic") is not None


def test_how_much_answer_in_words(session, store, hb):
    turn, _ = with_worker(
        store, use(item("rice", None)), lambda: session.answer("I used some rice")
    )
    assert turn.speech == "How much rice did you use?"
    turn, _ = with_worker(
        store, reading(answer="two hundred grams"), lambda: session.answer("two hundred grams")
    )
    assert hb.item_named("rice").quantity == pytest.approx(0.8)
    assert turn.speech.endswith(NEXT_REMOVE)


# Seen on the M1's qwen2.5:7b: a short answer read as nothing, as "other",
# or as the question's own item restated. The words are then read by the
# engine's own rules, as stage 1 read every answer.


def test_same_place_the_model_missed_is_still_the_answer(session, store, hb):
    with_worker(
        store,
        add(item("butter", 1, place="kitchen rack")),
        lambda: session.answer("I put butter on the kitchen rack"),
    )
    with_worker(store, add(item("jam", 1)), lambda: session.answer("I bought jam"))
    turn, _ = with_worker(store, reading(), lambda: session.answer("same place"))
    assert hb.item_named("jam", "rack") is not None
    assert "in the kitchen rack" in turn.speech


def test_a_number_the_model_read_as_other_is_still_the_answer(session, store, hb):
    turn, _ = with_worker(
        store,
        add(item("milk", 1, "litre", "fridge")),
        lambda: session.answer("I bought a litre of milk for the fridge"),
    )
    assert turn.speech == "You have milk in packets. How many packets is a litre?"
    turn, _ = with_worker(store, reading(request("other")), lambda: session.answer("two"))
    assert hb.item_named("milk", "fridge").quantity == 4
    assert turn.speech.endswith(NEXT_ADD)


@pytest.mark.parametrize(
    "said, restated, left",
    [
        ("about two hundred grams", item("rice", 200, "g"), 0.8),
        ("all of it", item("rice", None, all_=True), 0),
    ],
)
def test_an_amount_the_model_restated_is_still_the_answer(session, store, hb, said, restated, left):
    with_worker(store, use(item("rice", None)), lambda: session.answer("I used some rice"))
    turn, _ = with_worker(store, use(restated), lambda: session.answer(said))
    assert hb.item_named("rice").quantity == pytest.approx(left)
    assert turn.speech.endswith(NEXT_REMOVE)


def test_a_restated_item_with_no_answer_is_not_a_new_request(session, store, hb):
    with_worker(store, use(item("rice", None)), lambda: session.answer("I used some rice"))
    turn, _ = with_worker(
        store, use(item("rice", None)), lambda: session.answer("the rice, you know")
    )
    assert turn.speech == f"{CAUGHT_NOTHING} How much rice did you use?"
    assert hb.item_named("rice").quantity == 1


def test_words_are_not_an_answer_when_the_reply_asks_for_something_else(session, store, hb):
    # "finished" alone reads as "all of it"; the milk is a request of its own.
    with_worker(store, use(item("rice", None)), lambda: session.answer("I used some rice"))
    turn, _ = with_worker(
        store,
        use(item("milk", None, all_=True)),
        lambda: session.answer("I finished the milk"),
    )
    assert turn.speech == f"{FINISH_FIRST} How much rice did you use?"
    assert hb.item_named("rice").quantity == 1


def test_a_no_the_model_missed_still_answers_should_i_add_it(session, store, hb):
    with_worker(
        store,
        add(item("suitcase", 1, place="loft")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    turn, _ = with_worker(store, reading(), lambda: session.answer("no, don't add it"))
    assert turn.speech == "Where should the suitcase go, then?"
    assert hb.place_named("loft") is None


def test_an_item_given_only_a_place_is_put_away(session, store, hb):
    # qwen2.5:7b read this as a place for the jam and a find, with no add.
    turn, _ = with_worker(
        store,
        reading(request("find", target="eggs"), places=[("jam", "Pantry")]),
        lambda: session.answer("I kept the jam in the pantry, and where are the eggs"),
    )
    assert hb.item_named("jam", "pantry") is not None
    assert turn.speech == (
        f"Saved 1 jam, in the pantry. You have 6 eggs, in the refrigerator. {NEXT_ADD}"
    )
    session.intent("UndoIntent")
    assert hb.item_named("jam") is None


def test_a_place_the_model_put_in_an_adds_target_is_where_it_goes(session, store, hb):
    # qwen2.5:7b read "I kept my saree in the storeroom almirah" as an add of
    # the saree with no place, and the place as the request's target.
    turn, _ = with_worker(
        store,
        reading(request("add", item("saree", category="Clothes"), target="guest room almirah")),
        lambda: session.answer("I kept my saree in the guest room almirah"),
    )
    assert hb.item_named("saree", "guest-almirah") is not None
    assert turn.speech == f"Saved 1 saree, in the guest room almirah. {NEXT_ADD}"


def test_a_place_the_model_put_in_a_uses_target_picks_the_item(session, store, hb):
    hb.add_item("Milk", 1, "pantry", "packet")
    turn, _ = with_worker(
        store,
        reading(request("use", item("milk", all_=True), target="the pantry")),
        lambda: session.answer("I finished the milk in the pantry"),
    )
    assert turn.speech == f"There's no milk left. It was in the pantry. {NEXT_REMOVE}"
    assert hb.item_named("milk", "fridge").quantity == 2


def test_an_adds_target_naming_its_own_item_is_not_a_place(session, store, hb):
    turn, _ = with_worker(
        store,
        reading(request("add", item("butter"), target="butter")),
        lambda: session.answer("I bought butter"),
    )
    assert turn.speech == "Where are you keeping the butter?"
    assert hb.writes == []


def _asked_where_then(session, store):
    with_worker(
        store,
        add(item("old fan", 1, place="shed", category="Household")),
        lambda: session.answer("I put the old fan in the shed"),
    )
    turn = session.answer("no")
    assert turn.speech == "Where should the old fan go, then?"


@pytest.mark.parametrize(
    "reading_of",
    [
        # Seen on the Echo: the same question back, silently, every time.
        reading(places=[("fan", "Attic")]),
        reading(request("add", item("old fan", 1, place="attic"))),
        reading(request("add", item("old fan", 1), target="attic")),
        reading(),
    ],
)
def test_a_where_answer_the_model_misshapes_is_read_from_the_words(session, store, hb, reading_of):
    _asked_where_then(session, store)
    turn, _ = with_worker(store, reading_of, lambda: session.answer("the attic"))
    assert turn.speech == f"Saved 1 old fan, in the attic. {NEXT_ADD}"
    assert hb.item_named("old fan", "attic") is not None


def test_a_where_answer_read_from_the_words_can_ask_which(session, store, hb):
    _asked_where_then(session, store)
    turn, _ = with_worker(store, reading(), lambda: session.answer("the almirah"))
    assert turn.speech == "The bedroom almirah or the guest room almirah?"


def test_a_where_answer_read_from_the_words_never_makes_a_place(session, store, hb):
    _asked_where_then(session, store)
    turn, _ = with_worker(store, reading(), lambda: session.answer("umm, the loft"))
    assert turn.speech == "Sorry, I didn't catch that. Where should the old fan go, then?"
    assert hb.writes == []


def test_a_where_answer_asking_for_more_is_not_read_from_the_words(session, store, hb):
    _asked_where_then(session, store)
    turn, _ = with_worker(
        store,
        reading(request("add", item("milk", 1, place="fridge"))),
        lambda: session.answer("I also bought milk for the fridge"),
    )
    # The fridge is the milk's, not the old fan's.
    assert turn.speech == f"{FINISH_FIRST} Where should the old fan go, then?"
    assert hb.item_named("old fan") is None


def _asked_which_almirah(session, store):
    turn, _ = with_worker(
        store,
        add(item("shawl", 1, place="almirah", category="Clothes")),
        lambda: session.answer("I kept the shawl in the almirah"),
    )
    assert turn.speech == "The bedroom almirah or the guest room almirah?"


@pytest.mark.parametrize(
    "reading_of",
    [
        reading(),
        reading(places=[("shawl", "Guest room Almirah")]),
        reading(request("add", item("shawl", 1, place="guest room almirah"))),
    ],
)
def test_a_which_place_answer_the_model_misshapes_is_read_from_the_words(
    session, store, hb, reading_of
):
    _asked_which_almirah(session, store)
    turn, _ = with_worker(store, reading_of, lambda: session.answer("the guest room one"))
    assert turn.speech == f"Saved 1 shawl, in the guest room almirah. {NEXT_ADD}"


def test_a_which_answer_asking_for_more_is_not_read_from_the_words(session, store, hb):
    _asked_which_almirah(session, store)
    turn, _ = with_worker(
        store,
        reading(request("add", item("milk", 1, place="guest room"))),
        lambda: session.answer("I also bought milk for the guest room"),
    )
    assert turn.speech == f"{FINISH_FIRST} The bedroom almirah or the guest room almirah?"
    assert hb.item_named("shawl") is None


def test_a_which_item_answer_the_model_missed_is_read_from_the_words(session, store, hb):
    hb.add_item("Milk", 1, "pantry", "packet")
    turn, _ = with_worker(
        store, use(item("milk", all_=True)), lambda: session.answer("I finished the milk")
    )
    assert turn.speech.endswith("?") and "pantry" in turn.speech
    turn, _ = with_worker(store, reading(), lambda: session.answer("the pantry one"))
    assert not turn.speech.startswith(CAUGHT_NOTHING)
    assert hb.item_named("milk", "pantry").quantity == 0
    assert hb.item_named("milk", "fridge").quantity == 2


def test_a_which_listing_answer_the_model_missed_is_read_from_the_words(session, store, hb):
    turn, _ = with_worker(
        store,
        reading(request("list", target="the almirah")),
        lambda: session.answer("what's in the almirah"),
    )
    assert turn.speech == "The bedroom almirah or the guest room almirah?"
    turn, _ = with_worker(store, reading(), lambda: session.answer("the guest room one"))
    assert not turn.speech.startswith(CAUGHT_NOTHING)
    assert "guest room almirah" in turn.speech


def test_an_add_the_model_left_unplaced_takes_the_place_said(session, store, hb):
    # qwen2.5:7b dropped the place from "I kept the mixer in the kitchen attic".
    turn, _ = with_worker(
        store,
        add(item("mixer", 1, category="Household")),
        lambda: session.answer("I kept the mixer in the attic"),
    )
    assert hb.item_named("mixer", "attic") is not None
    assert turn.speech == f"Saved 1 mixer, in the attic. {NEXT_ADD}"


def test_an_unplaced_add_to_a_shared_place_name_asks_which(session, store, hb):
    turn, _ = with_worker(
        store,
        add(item("shawl", 1, category="Clothes")),
        lambda: session.answer("I kept the shawl in the almirah"),
    )
    assert turn.speech == "The bedroom almirah or the guest room almirah?"
    assert hb.writes == []


@pytest.mark.parametrize(
    "said, reading_of",
    [
        # The item's own name is no place.
        ("I bought a new kitchen rack", add(item("kitchen rack", 1))),
        # Two places said: which one isn't for the skill to guess.
        ("I moved the jam from the pantry to the fridge", add(item("jam", 1))),
        # A listing's place is the listing's.
        (
            "I kept the jam, and what's in the fridge",
            reading(request("add", item("jam", 1)), request("list", target="the fridge")),
        ),
    ],
)
def test_an_unplaced_add_still_asks_where_unless_one_place_is_its_own(
    session, store, hb, said, reading_of
):
    turn, _ = with_worker(store, reading_of, lambda: session.answer(said))
    assert turn.speech.startswith("Where are you keeping the ")
    assert hb.writes == []


def test_a_sentence_place_is_not_used_when_the_model_placed_another_item(session, store, hb):
    turn, _ = with_worker(
        store,
        add(item("butter", 1, place="fridge"), item("jam", 1, "jar")),
        lambda: session.answer("I kept butter in the fridge and a jar of jam"),
    )
    assert hb.item_named("jam", "fridge") is None
    assert turn.speech.endswith("Where are you keeping the jam?")


def test_after_what_else_did_you_use_up_a_place_alone_is_a_use(session, store, hb):
    with_worker(store, use(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    turn, _ = with_worker(
        store,
        reading(places=[("milk", "Refrigerator")]),
        lambda: session.answer("the milk from the fridge"),
    )
    assert hb.item_named("milk", "fridge").quantity == 1
    assert turn.speech.endswith(NEXT_REMOVE)


def test_a_place_for_an_item_a_request_names_is_not_saved(session, store, hb):
    turn, _ = with_worker(
        store,
        reading(request("find", target="jam"), places=[("jam", "Pantry")]),
        lambda: session.answer("is the jam in the pantry"),
    )
    assert turn.speech == f"I don't have any jam recorded. {ANYTHING_ELSE}"
    assert hb.writes == []


def test_a_place_for_another_item_in_a_where_answer_is_put_away(session, store, hb):
    # qwen2.5:7b read "in the fridge, and I also got bread for the rack" as
    # places for the butter and the bread, with no add for the bread.
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    turn, _ = with_worker(
        store,
        reading(places=[("butter", "Refrigerator"), ("bread", "Kitchen rack")]),
        lambda: session.answer("in the fridge, and I also got bread for the rack"),
    )
    assert hb.item_named("butter", "fridge") is not None
    assert hb.item_named("bread", "rack") is not None
    assert turn.speech == (
        f"Saved 1 butter, in the refrigerator. Saved 1 bread, in the kitchen rack. {NEXT_ADD}"
    )


def test_a_place_for_an_item_never_said_is_not_saved_but_listed(session, store, hb):
    # qwen2.5:7b read "what all is there in the store room" as a place for
    # milk, which nobody mentioned, and nothing else: saving it would be a
    # wrong save, but the place is what the sentence was about.
    listed, _ = with_worker(
        store,
        reading(request("list", target="the kitchen")),
        lambda: session.answer("what's in the kitchen"),
    )
    turn, _ = with_worker(
        store,
        reading(places=[("milk", "Kitchen")]),
        lambda: session.answer("what all is there in the kitchen"),
    )
    assert turn.speech == listed.speech
    assert "kitchen" in turn.speech.lower()
    assert hb.writes == []


def test_places_for_unsaid_items_in_two_places_are_not_a_listing(session, store, hb):
    turn, _ = with_worker(
        store,
        reading(places=[("milk", "Kitchen"), ("drill", "Attic")]),
        lambda: session.answer("hmm, let me think"),
    )
    assert turn.speech == UNCLEAR
    assert hb.writes == []


def test_a_place_for_an_unsaid_item_in_a_where_answer_is_not_saved(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    turn, _ = with_worker(
        store,
        reading(places=[("butter", "Refrigerator"), ("milk", "Pantry")]),
        lambda: session.answer("in the fridge"),
    )
    assert hb.item_named("butter", "fridge") is not None
    assert hb.item_named("milk", "pantry") is None
    assert turn.speech == f"Saved 1 butter, in the refrigerator. {NEXT_ADD}"


def test_a_stray_place_in_another_answer_is_not_saved(session, store, hb):
    with_worker(store, use(item("rice", None)), lambda: session.answer("I used some rice"))
    with_worker(
        store,
        reading(answer="200 g", places=[("almirah", "Bedroom")]),
        lambda: session.answer("about two hundred grams"),
    )
    assert hb.item_named("rice").quantity == pytest.approx(0.8)
    assert hb.item_named("almirah") is None


def test_back_to_back_adds_without_a_place_are_asked_about_together(session, store, hb):
    turn, _ = with_worker(
        store,
        reading(request("add", item("milk", 2, "packet")), request("add", item("eggs", 6))),
        lambda: session.answer("I bought two packets of milk and six eggs"),
    )
    assert turn.speech == "Where are you keeping the milk and eggs?"
    with_worker(store, reading(answer="Refrigerator"), lambda: session.answer("the fridge"))
    assert hb.item_named("milk", "fridge").quantity == 4
    assert hb.item_named("eggs", "fridge").quantity == 12


def test_any_words_are_not_taken_as_a_place(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    turn, _ = with_worker(store, reading(), lambda: session.answer("hmm let me think"))
    assert turn.speech == f"{CAUGHT_NOTHING} Where are you keeping the butter?"
    assert hb.writes == []


@pytest.mark.parametrize(
    "reply",
    [
        lambda s: s.intent("AMAZON.YesIntent"),
        lambda s: s.answer("yes"),
        lambda s: s.intent("AMAZON.NoIntent"),
        lambda s: s.answer("no"),
    ],
    ids=["yes-intent", "yes-text", "no-intent", "no-text"],
)
def test_yes_or_no_while_an_answer_is_being_read_collects_it(session, store, hb, reply):
    # With a question waiting, a pending job is its answer: yes or no after
    # "say continue" collects that answer rather than answering the question.
    with_worker(
        store,
        add(item("suitcase", 1, place="loft")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    thread, _ = worker_replies(store, reading(answer="no"), delay_s=0.5)
    assert session.answer("no, not the loft").speech == STILL_WORKING
    thread.join(3)

    turn = reply(session)
    assert turn.speech == "Where should the suitcase go, then?"
    assert hb.place_named("loft") is None
    assert session.attributes["pending_job"] is None


def test_continue_collects_an_answer_still_being_read(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    thread, _ = worker_replies(store, reading(answer="Refrigerator"), delay_s=0.5)
    assert session.answer("in the fridge").speech == STILL_WORKING
    thread.join(3)

    turn = session.intent("ContinueIntent")
    assert turn.speech.startswith("Saved 1 butter, in the refrigerator.")
    assert session.attributes["question"] is None


@pytest.mark.parametrize(
    "reply",
    [
        lambda s, store: s.answer("no"),
        lambda s, store: with_worker(store, reading(answer="no"), lambda: s.answer("no leave it"))[
            0
        ],
    ],
    ids=["no-text", "worded-no"],
)
def test_no_to_a_question_drops_it(session, store, hb, reply):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    turn = reply(session, store)
    assert turn.speech.startswith("Okay, I've left that out.")
    assert turn.listens
    assert session.attributes["question"] is None
    assert hb.writes == []


def test_find_and_help_during_a_question_repeat_it(session, store):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    prompt = "Where are you keeping the butter?"

    find, _ = with_worker(
        store,
        reading(request("find", target="drill")),
        lambda: session.answer("where is the drill"),
    )
    assert find.speech == f"The drill is in the attic. {prompt}"
    help_turn = session.intent("AMAZON.HelpIntent")
    assert help_turn.speech.endswith(prompt)
    assert session.attributes["question"]["prompt"] == prompt


# --- undo -----------------------------------------------------------------------


def test_undo_after_two_item_add(session, store, hb):
    with_worker(
        store,
        add(item("butter", 1, place="fridge"), item("jam", 2, "jar", "fridge")),
        lambda: session.answer("I bought butter and two jars of jam in the fridge"),
    )
    assert hb.item_named("butter") is not None and hb.item_named("jam") is not None

    turn = session.intent("UndoIntent")
    assert turn.speech.startswith("Undone. I've taken out the butter and jam.")
    assert turn.listens
    assert hb.item_named("butter") is None and hb.item_named("jam") is None
    assert session.attributes["undo"] == []
    assert session.attributes["saved_count"] == 0
    assert session.intent("UndoIntent").speech.startswith("There's nothing to undo.")


@pytest.mark.parametrize("phrase", ["undo that", "that's wrong"])
def test_undo_heard_as_free_text(session, store, hb, phrase):
    with_worker(store, use(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    assert hb.item_named("eggs").quantity == 4

    turn = session.answer(phrase)
    assert hb.item_named("eggs").quantity == 6
    assert "back to 6" in turn.speech


def test_undo_worded_freely_goes_through_the_model(session, store, hb):
    with_worker(store, use(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    turn, _ = with_worker(store, reading(request("undo")), lambda: session.answer("forget that"))
    assert hb.item_named("eggs").quantity == 6
    assert "back to 6" in turn.speech


def test_an_undo_read_into_a_sentence_with_no_undo_word_is_ignored(session, store, hb):
    with_worker(store, use(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    # qwen2.5:7b read this as an undo plus an add.
    turn, _ = with_worker(
        store,
        reading(request("undo"), request("add", item("suitcase", 1, place="attic"))),
        lambda: session.answer("I put the empty suitcase in the attic"),
    )
    assert hb.item_named("eggs").quantity == 4
    assert hb.item_named("suitcase", "attic") is not None
    assert turn.speech == f"Saved 1 suitcase, in the attic. {NEXT_ADD}"


@pytest.mark.parametrize(
    "said", ["that was wrong, take it back", "scratch that", "galat ho gaya, hata do", "oops"]
)
def test_an_undo_worded_with_an_undo_word_still_undoes(session, store, hb, said):
    with_worker(store, use(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    turn, _ = with_worker(store, reading(request("undo")), lambda: session.answer(said))
    assert hb.item_named("eggs").quantity == 6
    assert "back to 6" in turn.speech


def test_an_undo_read_into_an_answer_with_no_undo_word_is_ignored(session, store, hb):
    with_worker(store, use(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    with_worker(store, add(item("jam", 1)), lambda: session.answer("I bought jam"))
    turn, _ = with_worker(
        store, reading(request("undo")), lambda: session.answer("put it at the back somewhere")
    )
    # Not an undo, so the question isn't dropped: it's asked again.
    assert session.attributes["question"] is not None
    assert hb.item_named("eggs").quantity == 4
    assert turn.speech == "Sorry, I didn't catch that. Where are you keeping the jam?"


def test_undo_drops_a_pending_question(session, store, hb):
    with_worker(
        store,
        add(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    with_worker(store, add(item("jam", 1)), lambda: session.answer("I bought jam"))
    assert session.attributes["question"] is not None
    writes = len(hb.writes)

    turn = session.answer("undo that")
    assert turn.speech.startswith("Okay, I've left that out.")
    assert turn.listens
    assert session.attributes["question"] is None
    # The jam sentence saved nothing, so nothing is reverted.
    assert hb.writes[writes:] == []
    assert hb.item_named("jam") is None


def test_undo_covers_place_created_in_the_chain(session, store, hb):
    with_worker(
        store,
        add(item("suitcase", 1, place="loft"), item("jam", 1)),
        lambda: session.answer("I put the suitcase in the loft and bought jam"),
    )
    turn, _ = with_worker(store, reading(answer="Pantry"), lambda: session.answer("the pantry"))
    assert turn.speech == "I don't have a place called the loft. Should I add it?"
    session.answer("yes")
    loft = hb.place_named("loft")
    assert hb.item_named("suitcase", loft.id) is not None
    assert hb.item_named("jam", "pantry") is not None

    turn = session.intent("UndoIntent")
    assert hb.place_named("loft") is None
    assert hb.item_named("suitcase") is None
    assert hb.item_named("jam") is None
    assert "I've removed the place called the loft." in turn.speech


# --- stopping and errors --------------------------------------------------------


@pytest.mark.parametrize(
    "stop",
    [
        lambda s: s.answer("stop"),
        lambda s: s.answer("cancel"),
        lambda s: s.intent("AMAZON.StopIntent"),
        lambda s: s.intent("AMAZON.CancelIntent"),
    ],
    ids=["stop-text", "cancel-text", "stop-intent", "cancel-intent"],
)
def test_stop_and_cancel_heard_as_free_text(session, stop):
    turn = stop(session)
    assert turn.speech == "Okay. Bye."
    assert turn.ends_session


def test_done_worded_freely_ends_the_session(session, store):
    turn, _ = with_worker(store, reading(request("done")), lambda: session.answer("I'm good"))
    assert turn.speech == "Okay. Bye."
    assert turn.ends_session


def _pending_job(session, store):
    thread, _ = worker_replies(store, add(item("butter", 1, place="fridge")), delay_s=0.5)
    session.answer("I bought butter in the fridge")
    assert session.attributes["pending_job"]
    return thread


def _pending_question(session, store):
    with_worker(store, add(item("jam", 1)), lambda: session.answer("I bought jam"))
    assert session.attributes["question"]


@pytest.mark.parametrize("pending", [_pending_job, _pending_question], ids=["job", "question"])
@pytest.mark.parametrize(
    "stop",
    [
        lambda s: s.answer("stop"),
        lambda s: s.intent("AMAZON.StopIntent"),
        lambda s: s.answer("that's all"),
    ],
    ids=["stop-text", "stop-intent", "thats-all"],
)
def test_stop_with_pending_work_says_it_was_not_saved(session, store, pending, stop):
    thread = pending(session, store)
    turn = stop(session)
    assert NOT_SAVED in turn.speech
    assert turn.speech.endswith("Bye.")
    assert turn.ends_session
    if thread:
        thread.join(3)


def test_stop_after_saving_counts_and_says_what_was_not_saved(session, store):
    with_worker(
        store,
        add(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    _pending_question(session, store)
    turn = session.answer("stop")
    assert turn.speech == f"Saved 1 item. {NOT_SAVED} Bye."


def test_homebox_down_during_answer_keeps_the_question(session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    question = session.attributes["question"]

    hb.fail = True
    turn = session.answer("the fridge")
    assert turn.speech.startswith(UNREACHABLE)
    assert turn.listens
    assert session.attributes["question"] == question
    assert queued(store) == 0

    hb.fail = False
    turn, _ = with_worker(
        store, reading(answer="Refrigerator"), lambda: session.answer("the fridge")
    )
    assert "Saved" in turn.speech


def test_homebox_down_during_undo_keeps_the_record(session, store, hb):
    with_worker(
        store,
        add(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    record = session.attributes["undo"]
    assert record

    hb.fail = True
    turn = session.intent("UndoIntent")
    assert turn.speech.startswith(UNREACHABLE)
    assert session.attributes["undo"] == record

    hb.fail = False
    session.intent("UndoIntent")
    assert hb.item_named("butter") is None


def test_homebox_down_during_a_worded_undo_keeps_the_record(session, store, hb):
    with_worker(
        store,
        add(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    record = session.attributes["undo"]

    # Homebox goes away after the model has read the sentence.
    thread, _ = worker_replies(
        store, reading(request("undo")), before_publish=lambda: setattr(hb, "fail", True)
    )
    turn = session.answer("forget that")
    thread.join(3)
    assert turn.speech.startswith(UNREACHABLE)
    assert NOT_SAVED not in turn.speech
    assert session.attributes["undo"] == record
    assert session.attributes["pending_job"] is None


def test_homebox_down_on_add_says_unreachable_and_queues_nothing(session, store, hb):
    hb.fail = True
    turn = session.answer("I bought butter in the fridge")
    assert turn.speech.startswith(UNREACHABLE)
    assert turn.listens
    assert queued(store) == 0
    assert session.attributes["pending_job"] is None


def test_homebox_down_after_the_model_answered_says_not_saved(session, store, hb):
    thread, _ = worker_replies(
        store,
        add(item("butter", 1, place="fridge")),
        before_publish=lambda: setattr(hb, "fail", True),
    )
    turn = session.answer("I bought butter in the fridge")
    thread.join(3)
    assert turn.speech.startswith(UNREACHABLE)
    assert NOT_SAVED in turn.speech
    assert turn.listens
    assert session.attributes["pending_job"] is None


def test_homebox_down_while_reading_the_places_said_says_not_saved(session, store, hb):
    thread, _ = worker_replies(
        store, add(item("mixer", 1)), before_publish=lambda: setattr(hb, "fail", True)
    )
    turn = session.answer("I kept the mixer in the attic")
    thread.join(3)
    assert turn.speech.startswith(UNREACHABLE)
    assert NOT_SAVED in turn.speech
    assert session.attributes["pending_job"] is None


def test_fallback_and_empty_slot_listen_again(session):
    fallback = session.intent("AMAZON.FallbackIntent")
    assert fallback.listens
    assert "didn't catch" in fallback.speech
    assert session.intent("AnswerIntent").listens


def test_every_built_in_intent_is_handled():
    for name in (
        "AMAZON.YesIntent",
        "AMAZON.NoIntent",
        "AMAZON.StopIntent",
        "AMAZON.CancelIntent",
        "AMAZON.HelpIntent",
        "AMAZON.FallbackIntent",
        "AMAZON.NavigateHomeIntent",
    ):
        assert name in HANDLED_INTENTS


# --- session attributes ---------------------------------------------------------


def test_session_attributes_stay_small(session, store):
    with_worker(
        store,
        add(item("butter", 1), item("jam", 2, "jar"), item("bread", 1, "loaf")),
        lambda: session.answer("I bought butter, two jars of jam and a loaf of bread"),
    )
    assert session.attributes["question"]["type"] == "where"
    assert len(json.dumps(session.attributes)) < 4000


# --- Homebox failing partway ------------------------------------------------------


def test_homebox_failing_mid_sentence_saves_nothing(session, store, hb):
    thread, _ = worker_replies(
        store,
        add(item("milk", 1, place="fridge"), item("butter", 1, place="fridge")),
        before_publish=lambda: setattr(hb, "write_budget", 1),
    )
    turn = session.answer("I bought milk and butter in the fridge")
    thread.join(3)

    assert turn.speech.startswith(UNREACHABLE)
    assert NOT_SAVED in turn.speech
    assert hb.item_named("milk").quantity == 2
    assert hb.item_named("butter") is None


def test_homebox_failing_mid_answer_keeps_the_question_and_saves_once(session, store, hb):
    with_worker(
        store,
        add(item("milk", 1), item("butter", 1)),
        lambda: session.answer("I bought milk and butter"),
    )
    question = session.attributes["question"]

    hb.write_budget = 1
    turn, _ = with_worker(
        store, reading(answer="Refrigerator"), lambda: session.answer("the fridge")
    )
    assert turn.speech.startswith(UNREACHABLE)
    assert turn.speech.endswith(question["prompt"])
    assert session.attributes["question"] == question
    assert hb.item_named("milk").quantity == 2

    turn, _ = with_worker(
        store, reading(answer="Refrigerator"), lambda: session.answer("the fridge")
    )
    assert "Saved" in turn.speech
    assert hb.item_named("milk").quantity == 3
    assert len(hb.items_named("butter")) == 1


def test_partly_saved_is_reported_and_undoable(session, store, hb):
    def homebox_goes_away():
        hb.write_budget, hb.write_failures = 1, 99

    thread, _ = worker_replies(
        store,
        add(item("bread", 1, place="kitchen rack"), item("butter", 1, place="fridge")),
        before_publish=homebox_goes_away,
    )
    turn = session.answer("I bought bread for the rack and butter for the fridge")
    thread.join(3)

    assert turn.speech.startswith(skill_module.PARTLY_SAVED)
    assert turn.listens
    bread = hb.item_named("bread")
    assert session.attributes["undo"] == [{"op": "item", "id": bread.id, "name": "bread"}]

    hb.write_budget = None
    session.intent("UndoIntent")
    assert hb.item_named("bread") is None


def test_partly_saved_while_answering_drops_the_question_and_is_undoable(session, store, hb):
    with_worker(
        store,
        add(item("bread", 1), item("butter", 1)),
        lambda: session.answer("I bought bread and butter"),
    )
    hb.write_budget, hb.write_failures = 1, 99
    turn, _ = with_worker(
        store, reading(answer="Kitchen rack"), lambda: session.answer("the kitchen rack")
    )

    assert turn.speech.startswith(skill_module.PARTLY_SAVED)
    assert session.attributes["question"] is None
    bread = hb.item_named("bread")
    assert session.attributes["undo"] == [{"op": "item", "id": bread.id, "name": "bread"}]

    hb.write_budget = None
    session.intent("UndoIntent")
    assert hb.item_named("bread") is None


def test_yes_retried_after_a_failure_creates_the_place_once(session, store, hb):
    with_worker(
        store,
        add(item("suitcase", 1, place="loft")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    hb.write_budget = 1  # the place is created, the suitcase is not
    assert session.answer("yes").speech.startswith(UNREACHABLE)

    assert "in the loft" in session.answer("yes").speech
    assert [p.name for p in hb.place_list].count("Loft") == 1


# --- a session that ends with something unsaved -----------------------------------
#
# Walking away from "say continue", or from a question, ends the session
# without the skill ending it. The next "open home box" says what wasn't
# saved, and offers to finish it while that's still possible.


def _later(monkeypatch, seconds: float) -> None:
    now = time.time()
    monkeypatch.setattr(skill_module, "_now", lambda: now + seconds)


def _walk_away_from_a_late_job(session, store):
    thread, _ = worker_replies(store, add(item("butter", 1, place="fridge")), delay_s=0.5)
    assert session.answer("I bought butter for the fridge").speech == STILL_WORKING
    session.end()
    thread.join(3)


@pytest.mark.parametrize(
    "finish",
    [lambda s: s.intent("ContinueIntent"), lambda s: s.intent("AMAZON.YesIntent")],
    ids=["continue", "yes"],
)
def test_a_job_left_behind_is_told_next_launch_and_can_be_finished(
    skill, session, store, hb, finish
):
    _walk_away_from_a_late_job(session, store)
    assert hb.item_named("butter") is None

    later = Session(skill)
    turn = later.launch()
    assert turn.speech == (
        "Home Box here. Your last one wasn't saved: I bought butter for the fridge. "
        "Should I finish it?"
    )
    assert not turn.ends_session
    assert not turn.listens  # waiting for yes, no or continue, like STILL_WORKING

    turn = finish(later)
    assert "Saved" in turn.speech
    assert hb.item_named("butter", "fridge") is not None


def test_no_leaves_a_resumed_job_out_and_carries_on(skill, session, store, hb):
    _walk_away_from_a_late_job(session, store)
    later = Session(skill)
    later.launch()

    turn = later.intent("AMAZON.NoIntent")
    assert turn.speech == f"{LEFT_OUT} {REPROMPT}"
    assert turn.listens
    assert not turn.ends_session
    assert later.attributes["pending_job"] is None
    assert hb.item_named("butter") is None

    # Dropped for real: the next sentence isn't refused as BUSY.
    turn, _ = with_worker(
        store,
        add(item("jam", 1, place="fridge")),
        lambda: later.answer("I bought jam for the fridge"),
    )
    assert "Saved" in turn.speech


def test_a_question_left_behind_is_asked_again_next_launch(skill, session, store, hb):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    session.end()

    later = Session(skill)
    turn = later.launch()
    assert turn.speech == (
        "Home Box here. Your last one wasn't saved: I bought butter. "
        "Where are you keeping the butter?"
    )
    assert turn.listens

    turn, _ = with_worker(store, reading(answer="Refrigerator"), lambda: later.answer("the fridge"))
    assert "Saved" in turn.speech
    assert hb.item_named("butter", "fridge") is not None


def test_a_job_that_never_answered_asks_you_to_say_it_again(
    skill, session, store, settings, monkeypatch
):
    # No worker at all: the result never comes.
    assert session.answer("I bought butter for the fridge").speech == STILL_WORKING
    session.end()
    _later(monkeypatch, settings.job_budget_s + 1)

    later = Session(skill)
    turn = later.launch()
    assert turn.speech == (
        "Home Box here. Your last one wasn't saved: I bought butter for the fridge. "
        "If you still want it, say it again."
    )
    assert turn.listens
    assert later.attributes["pending_job"] is None


def test_a_question_too_old_to_finish_asks_you_to_say_it_again(
    skill, session, store, settings, monkeypatch
):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    session.end()
    _later(monkeypatch, settings.result_ttl_s + 1)

    later = Session(skill)
    turn = later.launch()
    assert turn.speech == (
        "Home Box here. Your last one wasn't saved: I bought butter. "
        "If you still want it, say it again."
    )
    assert later.attributes["question"] is None


def test_what_was_not_saved_is_told_once(skill, session, store):
    with_worker(store, add(item("butter", 1)), lambda: session.answer("I bought butter"))
    session.end()

    Session(skill).launch()
    assert Session(skill).launch().speech == WELCOME


def test_nothing_unsaved_leaves_nothing_to_tell(skill, session, store):
    with_worker(
        store,
        add(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter for the fridge"),
    )
    # A listing question saves nothing, so leaving it unanswered loses nothing.
    turn, _ = with_worker(
        store,
        reading(request("list", target="almirah")),
        lambda: session.answer("what's in the almirah"),
    )
    assert turn.speech.endswith("?")
    session.end()

    assert Session(skill).launch().speech == WELCOME


# --- renaming ------------------------------------------------------------------

RENAME = reading(request("rename", item("chilli", place="fridge"), target="green chilli"))


def test_a_rename_is_read_back_and_undone(session, store, hb):
    cid = hb.add_item("Chilli", 1, "fridge")

    turn, _ = with_worker(
        store, RENAME, lambda: session.answer("change the chilli in the fridge to green chilli")
    )
    assert turn.speech == f"Renamed the chilli in the refrigerator to green chilli. {ANYTHING_ELSE}"
    assert hb.item_map[cid].name == "Green chilli"

    turn = session.answer("undo that")
    assert turn.speech == f"Undone. The green chilli is called chilli again. {ANYTHING_ELSE}"
    assert hb.item_map[cid].name == "Chilli"


def test_a_rename_without_a_renaming_word_is_not_acted_on(session, store, hb):
    # The model may read a plain add as a rename; only a sentence asking
    # for one renames anything.
    cid = hb.add_item("Chilli", 1, "fridge")

    turn, _ = with_worker(store, RENAME, lambda: session.answer("I bought green chilli"))

    assert turn.speech == UNCLEAR
    assert hb.item_map[cid].name == "Chilli"
    assert hb.writes == []


def test_a_rename_in_two_places_asks_which(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    rack = hb.add_item("Chilli", 1, "rack")
    rename = reading(request("rename", item("chilli"), target="green chilli"))

    turn, _ = with_worker(store, rename, lambda: session.answer("rename chilli to green chilli"))
    assert turn.speech == "The chilli in the refrigerator or the kitchen rack?"

    turn, _ = with_worker(
        store, reading(answer="the kitchen rack"), lambda: session.answer("the kitchen rack")
    )
    assert turn.speech == f"Renamed the chilli in the kitchen rack to green chilli. {ANYTHING_ELSE}"
    assert hb.item_map[rack].name == "Green chilli"


def test_a_rename_while_a_question_waits_is_told_to_wait(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    with_worker(
        store, reading(request("add", item("butter", 1))), lambda: session.answer("I bought butter")
    )

    turn, _ = with_worker(
        store, RENAME, lambda: session.answer("change the chilli to green chilli")
    )

    assert turn.speech == f"{FINISH_FIRST} Where are you keeping the butter?"
    assert not any(write[0] == "rename_item" for write in hb.writes)


def test_a_rename_with_a_no_runs_once_the_question_is_dropped(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    with_worker(
        store, reading(request("add", item("butter", 1))), lambda: session.answer("I bought butter")
    )
    no_and_rename = reading(request("rename", item("chilli"), target="green chilli"), answer="no")

    turn, _ = with_worker(
        store, no_and_rename, lambda: session.answer("no, but change the chilli to green chilli")
    )

    assert turn.speech == (
        f"{LEFT_OUT} Renamed the chilli in the refrigerator to green chilli. {ANYTHING_ELSE}"
    )


def test_a_rename_and_an_add_in_one_sentence_both_run(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    both = reading(
        request("rename", item("chilli"), target="green chilli"),
        request("add", item("onion", 1, place="kitchen rack")),
    )

    turn, _ = with_worker(
        store,
        both,
        lambda: session.answer("change chilli to green chilli and I bought an onion for the rack"),
    )

    assert turn.speech.startswith("Renamed the chilli in the refrigerator to green chilli. ")
    assert "Saved 1 onion" in turn.speech
    assert turn.speech.endswith(NEXT_ADD)


def test_homebox_down_while_reading_a_rename_says_not_saved(session, store, hb):
    hb.add_item("Chilli", 1, "fridge")
    thread, _ = worker_replies(store, RENAME, before_publish=lambda: setattr(hb, "fail", True))

    turn = session.answer("change the chilli to green chilli")
    thread.join(3)

    assert turn.speech == f"{UNREACHABLE} {NOT_SAVED}"


def test_a_rename_question_left_unanswered_is_noted():
    question = {
        "type": "which_item",
        "kind": "rename",
        "items": [],
        "prompt": "The chilli in the refrigerator or the kitchen rack?",
        "options": [],
        "subject": "0",
    }

    note = _unsaved_note({SAID_KEY: "rename chilli to green chilli", QUESTION_KEY: question})

    assert note is not None
    assert note["question"] == question


@pytest.mark.parametrize(
    "reply_reading",
    [
        # Seen in review: the restated rename ran again and renamed the other one.
        reading(
            request("rename", item("chilli", place="Refrigerator"), target="green chilli"),
            answer="Refrigerator",
        ),
        reading(request("rename", item("chilli", place="Refrigerator"), target="green chilli")),
    ],
)
def test_a_which_answer_restating_the_rename_renames_only_the_one_chosen(
    session, store, hb, reply_reading
):
    fridge = hb.add_item("Chilli", 1, "fridge")
    rack = hb.add_item("Chilli", 1, "rack")
    rename = reading(request("rename", item("chilli"), target="green chilli"))
    with_worker(store, rename, lambda: session.answer("rename chilli to green chilli"))

    turn, _ = with_worker(
        store,
        reply_reading,
        lambda: session.answer("change the one in the refrigerator to green chilli"),
    )

    assert turn.speech == (
        f"Renamed the chilli in the refrigerator to green chilli. {ANYTHING_ELSE}"
    )
    assert hb.item_map[fridge].name == "Green chilli"
    assert hb.item_map[rack].name == "Chilli"
