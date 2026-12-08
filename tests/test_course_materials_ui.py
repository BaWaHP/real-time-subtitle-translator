"""Exercise course folder selection, persistence and the recording-state guard."""
import os
from pathlib import Path
import subprocess
import sys


def test_course_folder_controls(tmp_path):
    script = r'''
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog
from config import AppConfig
from ui.main_window import MainWindow

app = QApplication([])
config = AppConfig()
config.classroom_enabled = True
window = MainWindow(config)
window.resize(760, 600)
window.show()
app.processEvents()
assert window.course_folder_button.isVisible()
assert not window.course_refresh_button.isEnabled()
assert window.start_button.geometry().bottom() <= window.centralWidget().height()
folder = str(Path("course fixtures") / ("資料" * 90))
requests = []
window.course_materials_requested.connect(requests.append)
with patch.object(QFileDialog, "getExistingDirectory", return_value=""):
    window.course_folder_button.click()
assert not requests
with patch.object(QFileDialog, "getExistingDirectory", return_value=folder):
    window.course_folder_button.click()
assert requests == [folder]
assert AppConfig.load().course_materials_folder == folder
assert window.course_folder_path.text() == folder
assert window.course_folder_path.toolTip() == folder
window.set_course_materials_status("已就绪 · 5 个文件")
assert window.course_materials_status.text() == "已就绪 · 5 个文件"
window.course_refresh_button.click()
assert requests == [folder, folder]
window.set_busy(True)
assert not window.course_folder_button.isEnabled()
window.set_busy(False)
window.set_running(True)
window.pause_button.click()
for button in (window.course_folder_button, window.course_refresh_button, window.course_clear_button):
    assert not button.isEnabled()
    button.click()
assert requests == [folder, folder]
window.set_running(False)
window.source_mode_combo.setCurrentIndex(window.source_mode_combo.findData("edge"))
assert not window.course_materials_controls.isVisible()
window.source_mode_combo.setCurrentIndex(window.source_mode_combo.findData("system"))
assert window.course_materials_controls.isVisible()
window.classroom_check.click()
assert not window.course_materials_controls.isVisible()
window.classroom_check.click()
window.course_clear_button.click()
assert requests == [folder, folder, ""]
assert not window.course_folder_path.text() and not window.course_refresh_button.isEnabled()
assert not AppConfig.load().course_materials_folder
window.finish_close()
'''
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1", LOCALAPPDATA=str(tmp_path)),
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
