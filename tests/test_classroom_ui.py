"""Exercise the optional classroom controls without opening a meeting."""

import os
from pathlib import Path
import subprocess
import sys


def test_classroom_controls_and_nonactivating_answer_window(tmp_path):
    script = r'''
import ctypes
from ctypes import wintypes
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from config import AppConfig
from ui.classroom_overlay import ClassroomHotkey
from ui.main_window import MainWindow

app = QApplication([])
config = AppConfig()
config.save = lambda: None
window = MainWindow(config)
window.show()
assert not window.classroom_check.isChecked()
assert not window.classroom_auto_check.isEnabled()
assert not window.classroom_answer_button.isEnabled()
window.classroom_check.click()
window.classroom_auto_check.click()
assert config.classroom_enabled and not config.classroom_auto
window.set_running(True)
hits = []
window.classroom_answer_requested.connect(lambda: hits.append(1))
window.classroom_answer_button.click()
assert hits == [1]
panel = window.classroom_overlay
window.show_classroom_answer("问题：机会成本是什么？\n\nI would compare the alternatives.")
assert panel.isVisible() and "alternatives" in panel.body.toPlainText()
assert panel.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
assert panel.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
panel.close()
assert not panel.isVisible() and window.isVisible()
window.show_classroom_status("正在准备回答…")
assert panel.isVisible()
window.pause_button.click()
window.show_classroom_answer("stale")
assert not panel.isVisible() and not panel.body.toPlainText()
window.classroom_answer_button.click()
assert hits == [1]
window.pause_button.click()
window.classroom_answer_button.click()
assert hits == [1, 1]
window.set_running(False)
window.source_mode_combo.setCurrentIndex(window.source_mode_combo.findData("edge"))
assert not window.classroom_controls.isVisible()
window.set_running(True)
window.show_classroom_answer("stale")
assert not panel.isVisible()
window.set_running(False)
window.finish_close()

# Exercise the ctypes MSG field names used on the Windows delivery path.
key = ClassroomHotkey(lambda: hits.append(2))
key.hwnd = wintypes.HWND(123)
message = wintypes.MSG()
message.hWnd, message.message, message.wParam = 123, 0x0312, key.HOTKEY_ID
assert key.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message))[0]
assert hits == [1, 1, 2]
message.hWnd = 321
assert not key.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message))[0]
'''
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1", LOCALAPPDATA=str(tmp_path)),
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
