"""End-to-end turn tests: real ask-sdk dispatch over fake Redis and a fake Homebox."""

import json
import time

import pytest

import homebox_alexa.skill as skill_module
from envelopes import Session, item, parsed, worker_replies
from homebox_alexa.jobs import QUEUE_KEY
from homebox_alexa.skill import (
    ANYTHING_ELSE,
    BUSY,
    COULD_NOT,
    HANDLED_INTENTS,
    LEFT_OUT,
    NEXT_ADD,
    NEXT_REMOVE,
    NO_ITEMS,
    NOT_SAVED,
    NOTHING_WAITING,
    REPROMPT,
    STILL_WORKING,
    UNREACHABLE,
    WELCOME,
    build_skill,
)

PLACE_NAMES = [
    "Almirah",
    "Attic",
    "Bedroom",
    "Guest room",
    "Kitchen",
    "Kitchen rack",
    "Pantry",
    "Refrigerator",
]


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


# --- the asynchronous path ----------------------------------------------------


def test_launch_welcomes_and_listens(skill):
    turn = Session(skill).launch()
    assert turn.speech == WELCOME
    assert turn.listens
    assert not turn.ends_session
    assert turn.attributes["awaiting"] == "any"
    assert turn.attributes["saved_count"] == 0


def test_result_inside_first_wait_is_spoken_same_turn(session, store, hb):
    turn, _ = with_worker(
        store,
        parsed(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    assert "Saved" in turn.speech
    assert "in the refrigerator" in turn.speech
    assert turn.speech.endswith(NEXT_ADD)
    assert turn.listens
    assert session.attributes["pending_job"] is None
    assert hb.item_named("butter", "fridge") is not None


def test_late_result_defers_then_continue_collects(session, store, hb):
    thread, _ = worker_replies(store, parsed(item("butter", 1, place="fridge")), delay_s=0.5)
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
    thread, _ = worker_replies(store, parsed(item("butter", 1, place="fridge")), delay_s=0.5)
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


def test_find_list_undo_answer_while_a_job_is_pending(session, store):
    thread, _ = worker_replies(store, parsed(item("butter", 1, place="fridge")), delay_s=0.6)
    session.answer("I bought butter in the fridge")
    job = session.attributes["pending_job"]

    find = session.answer("where are the eggs")
    assert find.speech.startswith("You have 6 eggs, in the refrigerator.")
    assert find.listens
    listing = session.intent("ListPlaceIntent", place="the fridge")
    assert listing.speech.startswith("In the refrigerator: ")
    undo = session.intent("UndoIntent")
    assert undo.speech.startswith("There's nothing to undo.")
    assert session.attributes["pending_job"] == job

    thread.join(3)
    assert "Saved" in session.intent("ContinueIntent").speech


def test_model_failure_says_could_not(session, store, hb):
    turn, _ = with_worker(
        store,
        {"ok": False, "items": [], "reason": "timeout"},
        lambda: session.answer("I bought butter"),
    )
    assert turn.speech == COULD_NOT
    assert turn.listens
    assert session.attributes["pending_job"] is None
    assert hb.writes == []


def test_no_items_in_the_result_says_so(session, store, hb):
    turn, _ = with_worker(store, parsed(), lambda: session.answer("I bought something"))
    assert turn.speech == NO_ITEMS
    assert turn.listens
    assert hb.writes == []


def test_job_carries_place_names(session, store):
    _, seen = with_worker(
        store,
        parsed(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    assert seen[0].places == PLACE_NAMES
    assert seen[0].kind == "add"
    assert seen[0].sentence == "I bought butter in the fridge"


def test_intents_send_their_sentences(session, store):
    _, seen = with_worker(
        store, parsed(item("eggs", 2)), lambda: session.intent("UseIntent", text="two eggs")
    )
    assert (seen[0].kind, seen[0].sentence) == ("remove", "I used two eggs")
    _, seen = with_worker(
        store, parsed(item("butter", 1, place="fridge")),
        lambda: session.intent("AddIntent", text="butter in the fridge"),
    )  # fmt: skip
    assert (seen[0].kind, seen[0].sentence) == ("add", "butter in the fridge")


# --- the stories --------------------------------------------------------------


def test_add_story_one_by_one(session, store, hb):
    turn, _ = with_worker(
        store,
        parsed(item("butter", 1), item("jam", 2, "jar")),
        lambda: session.answer("I bought butter and two jars of jam"),
    )
    assert turn.speech == "Where are you keeping the butter and jam?"
    assert turn.listens

    turn = session.answer("The fridge")
    assert turn.speech == f"Saved 1 butter and 2 jars of jam, in the refrigerator. {NEXT_ADD}"
    assert hb.item_named("jam", "fridge").quantity == 2

    turn, seen = with_worker(
        store,
        parsed(item("rice", 1, "kilo", "pantry")),
        lambda: session.answer("a kilo of rice in the pantry"),
    )
    assert seen[0].kind == "add"
    assert turn.speech == f"Rice is now 2 kilos, in the pantry. {NEXT_ADD}"

    turn = session.answer("That's all")
    assert turn.speech == "Saved 3 items. Bye."
    assert turn.ends_session


def test_next_item_without_opener_is_an_add(session, store):
    with_worker(
        store,
        parsed(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    _, seen = with_worker(
        store,
        parsed(item("jam", 1, "jar", "pantry")),
        lambda: session.answer("a jar of jam in the pantry"),
    )
    assert (seen[0].kind, seen[0].sentence) == ("add", "a jar of jam in the pantry")


def test_next_item_without_opener_after_a_removal_is_a_removal(session, store, hb):
    turn, _ = with_worker(store, parsed(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    assert turn.speech == f"You have 4 eggs left, in the refrigerator. {NEXT_REMOVE}"
    _, seen = with_worker(
        store, parsed(item("milk", 1)), lambda: session.answer("a packet of milk")
    )
    assert (seen[0].kind, seen[0].sentence) == ("remove", "a packet of milk")
    assert hb.item_named("milk").quantity == 1


def test_use_up_story(session, store, hb):
    turn, seen = with_worker(
        store,
        parsed(item("milk", None, all_=False)),
        lambda: session.intent("UseUpIntent", text="the milk"),
    )
    assert (seen[0].kind, seen[0].sentence) == ("remove_all", "I finished the milk")
    assert hb.item_named("milk").quantity == 0
    assert turn.speech == f"There's no milk left. It was in the refrigerator. {NEXT_REMOVE}"


def test_list_story_via_intent_and_via_free_text(session):
    turn = session.intent("ListPlaceIntent", place="the fridge")
    assert turn.speech == (
        "In the refrigerator: 6 eggs and 2 packets of milk. "
        f"You've run out of paneer. {ANYTHING_ELSE}"
    )
    assert turn.listens
    assert session.attributes["awaiting"] == "any"
    again = session.answer("what all items are available in the refrigerator")
    assert again.speech == turn.speech


def test_list_of_an_ambiguous_place_asks_which(session):
    turn = session.answer("what's in the almirah")
    assert turn.speech == "The bedroom almirah or the guest room almirah?"
    assert turn.listens
    turn = session.answer("the guest room one")
    assert turn.speech == f"There's nothing recorded in the guest room almirah. {ANYTHING_ELSE}"
    assert session.attributes["question"] is None


@pytest.mark.parametrize("heard", ["rice is left", "rice do we have", "rice"])
def test_find_intent_slot_drops_trailing_words(session, heard):
    # "how much {item}" can hand over "rice is left" as the item.
    assert session.intent("FindIntent", item=heard).speech.startswith(
        "You have 1 kilo of rice, in the pantry."
    )


def test_find_story(session):
    assert session.intent("FindIntent", item="the drill").speech == (
        f"The drill is in the attic. {ANYTHING_ELSE}"
    )
    assert session.answer("where is the paneer").speech.startswith(
        "There's no paneer left. It was in the refrigerator."
    )
    assert session.answer("do we have ghee").speech.startswith("I don't have any ghee recorded.")
    # After a find, a bare name is another find.
    assert session.answer("eggs").speech.startswith("You have 6 eggs, in the refrigerator.")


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
    with_worker(store, parsed(item("butter", 1)), lambda: session.answer("I bought butter"))
    assert session.attributes["question"]["type"] == "where"

    turn = reply(session)
    assert hb.item_named("butter", "fridge") is not None
    assert "in the refrigerator" in turn.speech
    assert session.attributes["question"] is None
    assert queued(store) == 0


def test_same_place_across_turns(session, store, hb):
    with_worker(
        store,
        parsed(item("butter", 1, place="kitchen rack")),
        lambda: session.answer("I put butter on the kitchen rack"),
    )
    turn, _ = with_worker(store, parsed(item("jam", 1)), lambda: session.answer("I bought jam"))
    assert turn.speech == "Where are you keeping the jam?"
    turn = session.answer("same place")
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
        parsed(item("suitcase", 1, place="loft", category="Household")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    assert turn.speech == "I don't have a place called the loft. Should I add it?"

    turn = reply(session)
    loft = hb.place_named("loft")
    assert loft is not None
    assert hb.item_named("suitcase", loft.id) is not None
    assert "in the loft" in turn.speech


def test_unknown_place_no_asks_where_instead(session, store, hb):
    with_worker(
        store,
        parsed(item("suitcase", 1, place="loft")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    turn = session.intent("AMAZON.NoIntent")
    assert turn.speech == "Where should the suitcase go, then?"
    assert hb.place_named("loft") is None
    session.answer("the attic")
    assert hb.item_named("suitcase", "attic") is not None


def test_how_much_answer_in_words(session, store, hb):
    turn, _ = with_worker(
        store, parsed(item("rice", None)), lambda: session.answer("I used some rice")
    )
    assert turn.speech == "How much rice did you use?"
    turn = session.answer("two hundred grams")
    assert hb.item_named("rice").quantity == pytest.approx(0.8)
    assert turn.speech.endswith(NEXT_REMOVE)


def test_question_wins_over_pending_job_for_yes(session, store, hb):
    with_worker(
        store,
        parsed(item("suitcase", 1, place="loft")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    job = store.submit("add", "I bought jam", [])
    session.attributes["pending_job"] = job
    session.attributes["pending_kind"] = "add"

    session.intent("AMAZON.YesIntent")
    assert hb.place_named("loft") is not None
    assert session.attributes["pending_job"] == job


def test_no_to_a_question_drops_it(session, store, hb):
    with_worker(store, parsed(item("butter", 1)), lambda: session.answer("I bought butter"))
    turn = session.answer("no")
    assert turn.speech.startswith("Okay, I've left that out.")
    assert turn.listens
    assert session.attributes["question"] is None
    assert hb.writes == []


def test_find_and_help_during_a_question_repeat_it(session, store):
    with_worker(store, parsed(item("butter", 1)), lambda: session.answer("I bought butter"))
    prompt = "Where are you keeping the butter?"

    find = session.answer("where is the drill")
    assert find.speech == f"The drill is in the attic. {prompt}"
    help_turn = session.intent("AMAZON.HelpIntent")
    assert help_turn.speech.endswith(prompt)
    assert session.attributes["question"]["prompt"] == prompt


# --- undo -----------------------------------------------------------------------


def test_undo_after_two_item_add(session, store, hb):
    with_worker(
        store,
        parsed(item("butter", 1, place="fridge"), item("jam", 2, "jar", "fridge")),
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
    with_worker(store, parsed(item("eggs", 2)), lambda: session.answer("I used two eggs"))
    assert hb.item_named("eggs").quantity == 4

    turn = session.answer(phrase)
    assert hb.item_named("eggs").quantity == 6
    assert "back to 6" in turn.speech


def test_undo_drops_a_pending_question(session, store, hb):
    with_worker(
        store,
        parsed(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    with_worker(store, parsed(item("jam", 1)), lambda: session.answer("I bought jam"))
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
        parsed(item("suitcase", 1, place="loft"), item("jam", 1)),
        lambda: session.answer("I put the suitcase in the loft and bought jam"),
    )
    assert session.answer("the pantry").speech == (
        "I don't have a place called the loft. Should I add it?"
    )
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


def _pending_job(session, store):
    thread, _ = worker_replies(store, parsed(item("butter", 1, place="fridge")), delay_s=0.5)
    session.answer("I bought butter in the fridge")
    assert session.attributes["pending_job"]
    return thread


def _pending_question(session, store):
    with_worker(store, parsed(item("jam", 1)), lambda: session.answer("I bought jam"))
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
        parsed(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter in the fridge"),
    )
    _pending_question(session, store)
    turn = session.answer("stop")
    assert turn.speech == f"Saved 1 item. {NOT_SAVED} Bye."


def test_homebox_down_during_answer_keeps_the_question(session, store, hb):
    with_worker(store, parsed(item("butter", 1)), lambda: session.answer("I bought butter"))
    question = session.attributes["question"]

    hb.fail = True
    turn = session.answer("the fridge")
    assert turn.speech.startswith(UNREACHABLE)
    assert turn.listens
    assert session.attributes["question"] == question

    hb.fail = False
    assert "Saved" in session.answer("the fridge").speech


def test_homebox_down_during_undo_keeps_the_record(session, store, hb):
    with_worker(
        store,
        parsed(item("butter", 1, place="fridge")),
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


def test_list_and_find_work_with_the_model_down(session, store):
    # No worker at all.
    assert session.answer("what's in the attic").speech == f"In the attic: drill. {ANYTHING_ELSE}"
    assert session.intent("FindIntent", item="rice").speech == (
        f"You have 1 kilo of rice, in the pantry. {ANYTHING_ELSE}"
    )
    assert queued(store) == 0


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
        parsed(item("butter", 1, place="fridge")),
        before_publish=lambda: setattr(hb, "fail", True),
    )
    turn = session.answer("I bought butter in the fridge")
    thread.join(3)
    assert turn.speech.startswith(UNREACHABLE)
    assert NOT_SAVED in turn.speech
    assert turn.listens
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
        parsed(item("butter", 1), item("jam", 2, "jar"), item("bread", 1, "loaf")),
        lambda: session.answer("I bought butter, two jars of jam and a loaf of bread"),
    )
    assert session.attributes["question"]["type"] == "where"
    assert len(json.dumps(session.attributes)) < 4000


# --- the review's findings --------------------------------------------------------


def test_have_kept_is_an_add(session, store):
    _, seen = with_worker(
        store,
        parsed(item("milk", 2, "packet", place="fridge")),
        lambda: session.answer("I have kept two packets of milk in the fridge"),
    )
    assert [job.kind for job in seen] == ["add"]


def test_homebox_failing_mid_sentence_saves_nothing(session, store, hb):
    thread, _ = worker_replies(
        store,
        parsed(item("milk", 1, place="fridge"), item("butter", 1, place="fridge")),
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
        parsed(item("milk", 1), item("butter", 1)),
        lambda: session.answer("I bought milk and butter"),
    )
    question = session.attributes["question"]

    hb.write_budget = 1
    turn = session.answer("the fridge")
    assert turn.speech.startswith(UNREACHABLE)
    assert session.attributes["question"] == question
    assert hb.item_named("milk").quantity == 2

    assert "Saved" in session.answer("the fridge").speech
    assert hb.item_named("milk").quantity == 3
    assert len(hb.items_named("butter")) == 1


def test_partly_saved_is_reported_and_undoable(session, store, hb):
    def homebox_goes_away():
        hb.write_budget, hb.write_failures = 1, 99

    thread, _ = worker_replies(
        store,
        parsed(item("bread", 1, place="kitchen rack"), item("butter", 1, place="fridge")),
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
        parsed(item("bread", 1), item("butter", 1)),
        lambda: session.answer("I bought bread and butter"),
    )
    hb.write_budget, hb.write_failures = 1, 99
    turn = session.answer("the kitchen rack")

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
        parsed(item("suitcase", 1, place="loft")),
        lambda: session.answer("I put the suitcase in the loft"),
    )
    hb.write_budget = 1  # the place is created, the suitcase is not
    assert session.answer("yes").speech.startswith(UNREACHABLE)

    assert "in the loft" in session.answer("yes").speech
    assert [p.name for p in hb.place_list].count("Loft") == 1


def test_how_much_answer_with_an_opener(session, store, hb):
    with_worker(store, parsed(item("rice", None)), lambda: session.answer("I used some rice"))
    turn = session.answer("I used two hundred grams")
    assert hb.item_named("rice").quantity == pytest.approx(0.8)
    assert turn.speech.endswith(NEXT_REMOVE)


# --- a session that ends with something unsaved -----------------------------------
#
# Walking away from "say continue", or from a question, ends the session
# without the skill ending it. The next "open home box" says what wasn't
# saved, and offers to finish it while that's still possible.


def _later(monkeypatch, seconds: float) -> None:
    now = time.time()
    monkeypatch.setattr(skill_module, "_now", lambda: now + seconds)


def _walk_away_from_a_late_job(session, store):
    thread, _ = worker_replies(store, parsed(item("butter", 1, place="fridge")), delay_s=0.5)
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
        parsed(item("jam", 1, place="fridge")),
        lambda: later.answer("I bought jam for the fridge"),
    )
    assert "Saved" in turn.speech


def test_a_question_left_behind_is_asked_again_next_launch(skill, session, store, hb):
    with_worker(store, parsed(item("butter", 1)), lambda: session.answer("I bought butter"))
    session.end()

    later = Session(skill)
    turn = later.launch()
    assert turn.speech == (
        "Home Box here. Your last one wasn't saved: I bought butter. "
        "Where are you keeping the butter?"
    )
    assert turn.listens

    assert "Saved" in later.answer("the fridge").speech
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
    with_worker(store, parsed(item("butter", 1)), lambda: session.answer("I bought butter"))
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
    with_worker(store, parsed(item("butter", 1)), lambda: session.answer("I bought butter"))
    session.end()

    Session(skill).launch()
    assert Session(skill).launch().speech == WELCOME


def test_nothing_unsaved_leaves_nothing_to_tell(skill, session, store):
    with_worker(
        store,
        parsed(item("butter", 1, place="fridge")),
        lambda: session.answer("I bought butter for the fridge"),
    )
    # A listing question saves nothing, so leaving it unanswered loses nothing.
    assert session.answer("what's in the almirah").speech.endswith("?")
    session.end()

    assert Session(skill).launch().speech == WELCOME
