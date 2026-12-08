"""Non-activating answer window and the Windows classroom hotkey."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, Qt
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QVBoxLayout, QWidget


class ClassroomHotkey(QAbstractNativeEventFilter):
    """Register Ctrl+Alt+J only for the duration of an active classroom session."""

    HOTKEY_ID = 0x51AB

    def __init__(self, trigger):
        super().__init__()
        self.trigger = trigger
        self.hwnd = None

    def register(self, window: QWidget) -> bool:
        if self.hwnd is not None:
            return True
        app = QApplication.instance()
        if app.platformName() != "windows":
            return False
        hwnd = wintypes.HWND(int(window.winId()))
        # MOD_CONTROL | MOD_ALT | MOD_NOREPEAT prevents repeated requests on hold.
        if not ctypes.windll.user32.RegisterHotKey(hwnd, self.HOTKEY_ID, 0x4003, ord("J")):
            return False
        self.hwnd = hwnd
        app.installNativeEventFilter(self)
        return True

    def unregister(self) -> None:
        if self.hwnd is not None:
            ctypes.windll.user32.UnregisterHotKey(self.hwnd, self.HOTKEY_ID)
            QApplication.instance().removeNativeEventFilter(self)
            self.hwnd = None

    def nativeEventFilter(self, event_type, message):
        if self.hwnd is not None and bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.hWnd == self.hwnd.value and msg.wParam == self.HOTKEY_ID:
                self.trigger()
                return True, 0
        return False, 0


class ClassroomOverlay(QWidget):
    def __init__(self):
        flags = (Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTitleHint
                 | Qt.WindowType.WindowCloseButtonHint)
        super().__init__(None, flags)
        self.setWindowTitle("课堂问答")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMinimumSize(260, 130)
        self.resize(430, 220)
        self._display = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.body = QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.body.setStyleSheet(
            "QPlainTextEdit {background: #172230; color: #eef5fb; border: 0; padding: 14px;"
            "font: 17px 'Microsoft YaHei UI', 'Segoe UI'; selection-background-color: #285448;}"
        )
        layout.addWidget(self.body)

    def show_text(self, text: str, screen_index: int) -> None:
        self.body.setPlainText(text)
        screens = QApplication.screens()
        if screens:
            screen = screens[screen_index] if 0 <= screen_index < len(screens) else screens[0]
            bounds = screen.availableGeometry()
            if screen.name() != self._display or not bounds.intersects(self.frameGeometry()):
                self._display = screen.name()
                self.resize(min(self.width(), bounds.width()), min(self.height(), bounds.height()))
                self.move(max(bounds.x(), bounds.right() - self.width() - 24), bounds.y() + 42)
        self.show()

    def clear(self) -> None:
        self.hide()
        self.body.clear()
