"""Keep a short live transcript and generate classroom answers off the GUI thread."""
from __future__ import annotations

from collections import deque
import re
import threading
import time
from typing import Callable

from PySide6.QtCore import QObject, Qt, Signal, Slot


_QUESTION_START = re.compile(
    r"(?:^|[.!;:,]\s*)(?:(?:and|but|so|okay|ok|now|then|well|alright)\b[,\s]+)*"
    r"(?:"
    r"(?:who|what|which|where|why|how|whose)\b"
    r"(?!\s+(?:i|we|you|they|he|she|it|this|that)\b)"
    r"|when\s+(?:is|are|was|were|do|does|did|can|could|will|would|should|might)\b"
    r"|(?:is|are|was|were|do|does|did|have|has|can|could|would|should|will|might)\s+"
    r"(?:you|we|i|it|he|she|they|someone|somebody|anyone|anybody|everyone|there|the|a|an|that|this)\b"
    r"|(?:any\s+(?:ideas|thoughts|examples|suggestions)|thoughts\s+on)\b"
    r"|(?:please\s+)?(?:tell\s+(?:me|us)|give\s+(?:me|us)|walk\s+(?:me|us)\s+through|"
    r"explain\s+(?:why|how|the)|describe\s+(?:how|the))\b"
    r"|(?:i(?:'d| would)\s+like\s+(?:(?:you|someone|somebody)\s+to|to\s+hear\s+your\s+thoughts)|"
    r"(?:i(?:'m| am)\s+(?:curious|wondering)|i\s+wonder)\s+(?:if|what|whether|how|why))\b"
    r")", re.IGNORECASE,
)
_INCOMPLETE = re.compile(
    r"\b(?:the|a|an|of|to|with|from|in|for|and|or|because|between|whether|"
    r"(?:can|could|would) you|what do you think about)\W*$", re.IGNORECASE,
)


def _looks_like_question(text: str) -> bool:
    return "?" in text or bool(_QUESTION_START.search(text.replace("’", "'")))


class ClassroomAnswers(QObject):
    status = Signal(str)
    answer = Signal(str)
    error = Signal(str)
    idle = Signal()
    _notification = Signal(object, str, str)

    context_seconds = 100
    settle_seconds = .65
    # The VAD can split continuous speech every four seconds. Allow the next
    # recognized segment to finish an unpunctuated or visibly unfinished question.
    continuation_seconds = 5.0
    max_collection_seconds = 10.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.RLock()
        self._history: deque[tuple[float, str]] = deque(maxlen=64)
        self._generate: Callable | None = None
        self._automatic = True
        self._request: threading.Event | None = None
        self._timer: threading.Timer | None = None
        self._pending_auto = False
        self._collect_until = 0.0
        self._workers = 0
        self._sequence = 0
        self._requested_sequence = -1
        self._last_question = ("", 0.0)
        self._notification.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        """Whether a model call still holds resources, including cancelled calls."""
        with self._lock:
            return self._workers > 0

    def start(self, answer_question: Callable, *, automatic: bool = True) -> None:
        with self._lock:
            self.stop()
            self._generate = answer_question
            self._automatic = automatic

    def stop(self) -> None:
        with self._lock:
            self._cancel()
            self._generate = None
            self._history.clear()
            self._last_question = ("", 0.0)
            self._requested_sequence = -1
            self._sequence = 0

    def set_automatic(self, enabled: bool) -> None:
        with self._lock:
            self._automatic = enabled
            if not enabled and self._pending_auto:
                self._cancel()

    def _cancel(self) -> None:
        if self._request is not None:
            self._request.set()
        if self._timer is not None:
            self._timer.cancel()
        self._request = None
        self._timer = None
        self._pending_auto = False

    def _prune(self, now: float) -> None:
        while self._history and now - self._history[0][0] > self.context_seconds:
            self._history.popleft()

    def add_transcript(self, text: str, ended_at: float | None = None) -> None:
        text = " ".join(text.split())
        if not text:
            return
        now = time.monotonic()
        ended_at = now if ended_at is None else ended_at
        key = text.casefold().rstrip(" .?!")
        with self._lock:
            if self._generate is None or now - ended_at > self.context_seconds:
                return
            self._prune(now)
            if self._history:
                previous_time, previous_text = self._history[-1]
                if ended_at < previous_time:
                    return
                if ended_at - previous_time < 6 and key == previous_text.casefold().rstrip(" .?!"):
                    return
            self._history.append((ended_at, text))
            self._sequence += 1
            if not self._automatic:
                return
            if _looks_like_question(text):
                last_key, last_time = self._last_question
                if last_key == key and ended_at - last_time < 8:
                    return
                self._last_question = (key, ended_at)
                self._collect_until = now + self.max_collection_seconds
            elif not self._pending_auto:
                return
            delay = self.settle_seconds
            if not text.endswith(("?", "!", ".")) or _INCOMPLETE.search(text):
                delay = self.continuation_seconds
            self._schedule(min(delay, max(0.0, self._collect_until - now)), automatic=True)

    def request_answer(self) -> None:
        with self._lock:
            if self._generate is None:
                self.status.emit("请先开启课堂问答。")
                return
            self._prune(time.monotonic())
            if not self._history:
                self.status.emit("还没有听到最近的英文内容。")
                return
            if self._request is not None and not self._pending_auto and self._requested_sequence == self._sequence:
                return
            self._schedule(0, automatic=False)

    def _schedule(self, delay: float, *, automatic: bool) -> None:
        self._cancel()
        request = threading.Event()
        self._request = request
        self._pending_auto = automatic
        self._requested_sequence = self._sequence
        self._timer = threading.Timer(delay, self._run, (request,))
        self._timer.name = "classroom-answer"
        self._timer.daemon = True
        self._timer.start()

    def _run(self, request: threading.Event) -> None:
        with self._lock:
            if self._request is not request or self._generate is None:
                return
            self._timer = None
            self._pending_auto = False
            self._workers += 1
            generate = self._generate
            transcript = [text for _, text in self._history]
        try:
            self._notification.emit(request, "status", "正在生成回答…")
            result = generate(transcript, cancel_event=request)
            if result and result.strip():
                self._notification.emit(request, "answer", result.strip())
            elif not request.is_set():
                self._notification.emit(request, "error", "模型没有返回文字，请重试。")
        except Exception as exc:
            if not request.is_set():
                self._notification.emit(request, "error", str(exc) or type(exc).__name__)
        finally:
            with self._lock:
                self._workers -= 1
                if self._workers == 0:
                    self.idle.emit()

    @Slot(object, str, str)
    def _deliver(self, request: threading.Event, kind: str, message: str) -> None:
        # Recheck on the GUI thread: stop or a newer question can arrive while
        # an already completed worker notification waits in Qt's event queue.
        with self._lock:
            if request is not self._request:
                return
            if kind == "status":
                self.status.emit(message)
            else:
                self._request = None
                if kind == "answer":
                    self.answer.emit(message)
                else:
                    self.error.emit(message)
