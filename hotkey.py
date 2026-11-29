"""Global hotkey listener (Win32 RegisterHotKey on its own thread).

RegisterHotKey binds the key to the thread that calls it and delivers
WM_HOTKEY through that thread's message queue, so a tiny dedicated thread is
used instead of fighting Tk's own message pump. The callback is never run on
the Tk thread: the listener only pushes an event into the app queue.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes
from typing import Any

log = logging.getLogger("micchain")

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008


class HotkeyListener(threading.Thread):
    """Push `(kind, "", None)` into `events` whenever the hotkey is pressed."""

    def __init__(
        self,
        events: Any,
        kind: str = "toggle_mute",
        modifiers: int = MOD_CONTROL | MOD_ALT,
        vk: int = 0x4D,                       # 'M'
        label: str = "Ctrl+Alt+M",
        hotkey_id: int = 1,
    ) -> None:
        super().__init__(daemon=True, name="micchain-hotkey")
        self.events = events
        self.kind = kind
        self.modifiers = modifiers
        self.vk = vk
        self.label = label
        self.hotkey_id = hotkey_id
        self._thread_id = 0
        self._stop_event = threading.Event()

    def run(self) -> None:
        user32 = ctypes.windll.user32
        self._thread_id = int(ctypes.windll.kernel32.GetCurrentThreadId())
        if self._stop_event.is_set():
            return

        if not user32.RegisterHotKey(None, self.hotkey_id, self.modifiers, self.vk):
            log.warning(
                "Global hotkey %s is already taken by another app - "
                "mute stays available from the menu and the tray.",
                self.label,
            )
            return

        msg = wintypes.MSG()
        try:
            while not self._stop_event.is_set():
                result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result in (0, -1):          # WM_QUIT or an error
                    break
                if msg.message == WM_HOTKEY and msg.wParam == self.hotkey_id:
                    self.events.put((self.kind, "", None))
        finally:
            user32.UnregisterHotKey(None, self.hotkey_id)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
