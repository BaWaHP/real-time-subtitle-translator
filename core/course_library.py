"""Prepare one selected course folder in the background and publish complete indexes."""
from __future__ import annotations

from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from pathlib import Path
import threading

from PySide6.QtCore import QObject, Qt, Signal, Slot

from core.course_materials import CourseMaterials


class CourseLibrary(QObject):
    status = Signal(str)
    idle = Signal()
    _completed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="course-materials")
        self._pending: set[Future] = set()
        self._current: Future | None = None
        self._cancel = threading.Event()
        self._index_lock = threading.Lock()
        self._index: CourseMaterials | None = None
        self._closed = False
        self._completed.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        return bool(self._pending)

    def _discard_selection(self) -> None:
        self._cancel.set()
        if self._current is not None:
            self._current.cancel()
        self._current = None
        with self._index_lock:
            self._index = None

    @Slot(str)
    def prepare(self, folder: str) -> None:
        if self._closed:
            return
        self._discard_selection()
        if not folder:
            self.status.emit("未选择资料，回答将参考最近的课堂对话。")
            return
        self.status.emit("正在本机准备资料… 就绪前，回答仅参考课堂对话。")
        self._cancel = threading.Event()
        future = self._executor.submit(CourseMaterials.build, Path(folder), cancel_event=self._cancel)
        self._current = future
        self._pending.add(future)
        future.add_done_callback(self._completed.emit)

    @Slot(object)
    def _finish(self, future: Future) -> None:
        self._pending.discard(future)
        if future is self._current:
            self._current = None
            try:
                index = future.result()
            except CancelledError:
                pass
            except Exception as exc:
                self.status.emit(f"资料准备失败，可重新选择或刷新。{exc}")
            else:
                with self._index_lock:
                    self._index = index
                parts = [f"资料已就绪 · {index.file_count} 个文件" if index.file_count
                         else "未找到可读取的课程文字。"]
                if index.skipped_count:
                    parts.append(f"跳过 {index.skipped_count} 个文件")
                if index.truncated:
                    parts.append("部分资料超出容量，可缩小所选文件夹")
                self.status.emit(" · ".join(parts))
        if not self.busy:
            self.idle.emit()

    def search(self, transcript: list[str]) -> list[dict]:
        with self._index_lock:
            index = self._index
        return index.search(transcript) if index is not None else []

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._discard_selection()
            self._executor.shutdown(wait=False, cancel_futures=True)
