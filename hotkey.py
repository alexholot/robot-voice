# -*- coding: utf-8 -*-
"""Глобальная горячая клавиша без хуков: опрос GetAsyncKeyState."""
from __future__ import annotations

import ctypes
import threading

# Виртуальные коды клавиш Windows
VK_CODES: dict[str, int] = {
    "F6": 0x75,
    "F7": 0x76,
    "F8": 0x77,
    "F9": 0x78,
    "F10": 0x79,
    "F11": 0x7A,
    "F12": 0x7B,
    "Right Ctrl": 0xA3,
    "Right Alt": 0xA5,
    "Right Shift": 0xA1,
    "Mouse 4": 0x05,
    "Mouse 5": 0x06,
    "Scroll Lock": 0x91,
}

HOTKEYS = [
    "F8",
    "F6",
    "F7",
    "F9",
    "F10",
    "F11",
    "F12",
    "Mouse 4",
    "Mouse 5",
    "Right Ctrl",
    "Right Alt",
    "Right Shift",
    "Scroll Lock",
]


class HotkeyWatcher(threading.Thread):
    """Слушает клавишу и вызывает on_start/on_stop в потоке-наблюдателе."""

    def __init__(self, key: str, mode: str, on_start, on_stop, poll: float = 0.02):
        super().__init__(daemon=True, name="HotkeyWatcher")
        self.key = key
        self.mode = mode
        self.on_start = on_start
        self.on_stop = on_stop
        self.poll = poll
        self._stop_event = threading.Event()
        self._active = False

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        vk = VK_CODES.get(self.key)
        if vk is None:
            vk = VK_CODES["F8"]
        user32 = ctypes.windll.user32
        try:
            user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            user32.GetAsyncKeyState.restype = ctypes.c_short
        except Exception:
            pass

        was_down = False
        while not self._stop_event.is_set():
            down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
            if self.mode == "toggle":
                if down and not was_down:
                    self._active = not self._active
                    try:
                        if self._active:
                            self.on_start()
                        else:
                            self.on_stop()
                    except Exception:
                        pass
            else:
                if down and not was_down:
                    try:
                        self.on_start()
                    except Exception:
                        pass
                elif not down and was_down:
                    try:
                        self.on_stop()
                    except Exception:
                        pass
            was_down = down
            self._stop_event.wait(self.poll)

    def reset(self) -> None:
        self._active = False
