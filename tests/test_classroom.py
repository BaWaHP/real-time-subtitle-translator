import threading
import time

from PySide6.QtCore import QCoreApplication
import pytest

from core.classroom import ClassroomAnswers, _looks_like_question


@pytest.fixture
def classroom():
    app = QCoreApplication.instance() or QCoreApplication([])
    service = ClassroomAnswers()
    service.settle_seconds = .035
    service.continuation_seconds = .12
    yield service
    service.stop()
    app.processEvents()


def wait_until(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return
        time.sleep(.005)
    pytest.fail("timed out waiting for classroom answer")


@pytest.mark.parametrize("text, expected", [
    ("So, why did it fail", True),
    ("What evidence supports the second option", True),
    ("Okay, could someone explain why that matters.", True),
    ("Alex, walk us through the calculation.", True),
    ("I’d like you to compare the two designs.", True),
    ("I wonder if you can give an example.", True),
    ("When should we choose this approach.", True),
    ("And what about cost?", True),
    ("Any thoughts on that", True),
    ("What we learned today matters.", False),
    ("When we increase the temperature, the pressure rises.", False),
    ("When temperatures rise, the pressure increases.", False),
    ("We know what the outcome was.", False),
])
def test_common_classroom_prompts(text, expected):
    assert _looks_like_question(text) is expected


def test_split_question_uses_context_and_ignores_duplicate_caption(classroom):
    transcripts, answers = [], []

    def generate(lines, *, cancel_event):
        transcripts.append(lines)
        return "题意：为什么？\nIt reduces pressure."

    classroom.answer.connect(answers.append)
    classroom.start(generate)
    classroom.add_transcript("The two systems use different pressures.")
    classroom.add_transcript("Can someone explain the")
    classroom.add_transcript("difference between them?")
    classroom.add_transcript("Difference between them?")
    wait_until(lambda: answers)
    assert transcripts == [[
        "The two systems use different pressures.", "Can someone explain the", "difference between them?",
    ]]
    assert "It reduces pressure." in answers[0]


def test_new_question_replaces_blocked_request_and_stop_cleans_up(classroom):
    first, release, finished = threading.Event(), threading.Event(), threading.Event()
    results = []
    classroom.answer.connect(results.append)

    def generate(lines, *, cancel_event):
        if lines[-1] == "What is the first option?":
            first.set()
            release.wait(2)
            assert cancel_event.is_set()
            finished.set()
            return "old"
        return "new"

    classroom.start(generate)
    classroom.add_transcript("What is the first option?")
    try:
        wait_until(first.is_set)
        classroom.add_transcript("Which option is cheaper?")
        wait_until(lambda: results == ["new"])
        classroom.stop()
        assert classroom.busy
    finally:
        release.set()
    wait_until(lambda: finished.is_set() and not classroom.busy)
    assert results == ["new"]


def test_stop_drops_already_queued_answer_and_manual_retries_after_error(classroom):
    answers, errors, states = [], [], []
    sent = threading.Event()
    classroom.answer.connect(answers.append)
    classroom.error.connect(errors.append)
    classroom.status.connect(states.append)

    def old(lines, *, cancel_event):
        sent.set()
        return "old"

    classroom.start(old, automatic=False)
    classroom.add_transcript("Initial lecture.")
    classroom.request_answer()
    assert sent.wait(2)
    # The event loop has not delivered the old worker's messages yet.
    classroom.stop()

    attempts = []

    def new(lines, *, cancel_event):
        attempts.append(lines)
        if len(attempts) == 1:
            raise RuntimeError("offline")
        return "new"

    classroom.start(new, automatic=False)
    classroom.request_answer()
    assert "还没有听到" in states[-1]
    classroom.add_transcript("Out of date", time.monotonic() - 130)
    classroom.add_transcript("A new topic to discuss.")
    classroom.request_answer()
    wait_until(lambda: errors)
    classroom.request_answer()
    wait_until(lambda: answers)
    assert errors == ["offline"]
    assert answers == ["new"]
    assert attempts == [["A new topic to discuss."]] * 2


def test_manual_press_accelerates_pending_auto_without_second_call(classroom):
    started, release = threading.Event(), threading.Event()
    calls, results = [], []
    classroom.answer.connect(results.append)

    def generate(lines, *, cancel_event):
        calls.append(lines)
        started.set()
        release.wait(2)
        return "answer"

    classroom.continuation_seconds = 5
    classroom.start(generate)
    classroom.add_transcript("Can you explain the")
    classroom.request_answer()
    try:
        wait_until(started.is_set)
        classroom.request_answer()
    finally:
        release.set()
    wait_until(lambda: results)
    assert len(calls) == 1
