import threading
import time

from PySide6.QtCore import QCoreApplication

from core.course_library import CourseLibrary
from core.course_materials import CourseMaterials


def wait_for_library(app, library):
    deadline = time.monotonic() + 5
    while library.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert not library.busy


def test_refresh_clear_and_cancelled_folder_never_reappears(tmp_path, monkeypatch):
    app = QCoreApplication.instance() or QCoreApplication([])
    first, second = tmp_path / "old", tmp_path / "current"
    first.mkdir()
    second.mkdir()
    (first / "old.md").write_text("The weather balloon ceiling is 300 metres.")
    lesson = second / "lesson.md"
    lesson.write_text("The weather balloon ceiling is 800 metres.")
    entered, release = threading.Event(), threading.Event()
    build = CourseMaterials.build

    def delayed_build(path, cancel_event=None):
        if path == first:
            entered.set()
            assert release.wait(5)
            # A slow reader can finish despite cancellation.
            return build(path)
        return build(path, cancel_event=cancel_event)

    monkeypatch.setattr(CourseMaterials, "build", delayed_build)
    library = CourseLibrary()
    query = ["What is the weather balloon ceiling?"]
    states = []
    library.status.connect(states.append)
    try:
        library.prepare(str(first))
        assert entered.wait(5)
        library.prepare(str(second))
        assert not library.search(query)
        release.set()
        wait_for_library(app, library)
        assert "800 metres" in library.search(query)[0]["text"]
        assert sum("已就绪" in state for state in states) == 1
        lesson.write_text("The weather balloon ceiling is 600 metres.")
        library.prepare(str(second))
        wait_for_library(app, library)
        assert "600 metres" in library.search(query)[0]["text"]
        library.prepare("")
        assert not library.search(query)
        library.prepare(str(tmp_path / "missing"))
        wait_for_library(app, library)
        assert "准备失败" in states[-1] and not library.search(query)
    finally:
        release.set()
        library.close()
        wait_for_library(app, library)
