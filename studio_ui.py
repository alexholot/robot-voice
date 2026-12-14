"""Voice Studio visuals: scalable stage, transport and audio envelope."""
from __future__ import annotations

import math
import time
import tkinter as tk
from tkinter import ttk

import numpy as np

BG = "#10101b"
CARD = "#191929"
CARD2 = "#25253a"
BORDER = "#33334b"
FG = "#f6f3ff"
MUTED = "#b1acc8"
ACCENT = "#b7a1ff"
ACCENT2 = "#e7a6ff"
GREEN = "#9ff4d8"
ORANGE = "#ffd08c"
RED = "#ffa1ae"
INK = "#181425"
PINK = "#ff9ea8"
STATE_COLORS = {"ready": ACCENT, "listen": PINK, "think": ACCENT2, "speak": GREEN, "error": RED}


def blend(a: str, b: str, amount: float) -> str:
    first, second = bytes.fromhex(a[1:]), bytes.fromhex(b[1:])
    return "#" + bytes(round(x + (y - x) * amount) for x, y in zip(first, second)).hex()


def audio_envelope(samples: np.ndarray, bars: int = 44) -> tuple[float, ...]:
    """Peak envelope for the waveform, with silence preserved."""
    audio = np.abs(np.asarray(samples, dtype=np.float32).reshape(-1))
    if not audio.size:
        return ()
    if len(audio) < bars:
        audio = np.pad(audio, (0, bars - len(audio)))
    peaks = np.array([part.max() for part in np.array_split(audio, bars)])
    return tuple(np.sqrt(np.clip(peaks / max(float(peaks.max()), 0.001), 0, 1)))


def system_motion_enabled() -> bool:
    try:
        import ctypes

        enabled = ctypes.c_int()
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    except (AttributeError, OSError):
        pass
    return True


class Stage(tk.Canvas):
    """A responsive gradient canvas with a native, keyboard-focusable record button."""

    def __init__(self, parent, command, *, motion: bool):
        super().__init__(parent, width=1, height=250, bg=CARD, highlightthickness=0)
        self.motion = motion
        self.state = "ready"
        self.level = 0.0
        self._image = None
        self._layout_call = None
        self._compact = False
        self._center = (0.0, 0.0)
        self._base = 45
        self._shape = self.create_image(0, 0, anchor="nw")
        self.create_text(0, 0, text="●  СТУДИЯ  /  01", fill=ACCENT, font=("Segoe UI", 10, "bold"),
                         anchor="w", tags="eyebrow")
        self.create_text(0, 0, text="Говори по-своему", fill=FG,
                         font=("Segoe UI", 31, "bold"), anchor="nw", tags="title")
        self.create_text(0, 0, text="Скажи фразу или набери текст.\nРобот озвучит её выбранным голосом.",
                         fill=MUTED, font=("Segoe UI", 11), anchor="nw", tags="copy")
        self.record = ttk.Button(self, text="●  Начать запись", style="Record.TButton", command=command)
        self.create_window(0, 0, window=self.record, anchor="nw", tags="record")
        self.create_text(0, 0, text="", fill=MUTED, font=("Segoe UI", 9), anchor="nw", tags="hint")
        for name in ("outer", "middle", "core"):
            self.create_oval(0, 0, 0, 0, tags=(name, "visual"))
        self.create_arc(0, 0, 0, 0, style="arc", width=3, tags=("arc", "visual"))
        self._bars = [self.create_line(0, 0, 0, 0, width=4, capstyle="round", tags="visual")
                      for _ in range(7)]
        self.bind("<Configure>", self._queue_layout)

    def _queue_layout(self, _event=None):
        if self._layout_call is None:
            self._layout_call = self.after_idle(self._layout)

    def _layout(self):
        self._layout_call = None
        width, height = self.winfo_width(), self.winfo_height()
        if width < 10:
            return
        self._compact = width < 640
        wanted_height = 340 if self._compact else 250
        if height != wanted_height:
            self.configure(height=wanted_height)
            return
        left = 20 if self._compact else 32
        self.coords("eyebrow", left, 27 if self._compact else 35)
        self.coords("title", left, 47 if self._compact else 55)
        title_size = 19 if width < 400 else 23 if self._compact else 31
        self.itemconfigure("title", font=("Segoe UI", title_size, "bold"),
                           width=width - left * 2 if self._compact else round(width * 0.61))
        self.coords("copy", left, 94 if self._compact else 120)
        self.itemconfigure("copy", width=width - left * 2 if self._compact else round(width * 0.59))
        self.coords("record", left, 251 if self._compact else 170)
        self.itemconfigure("record", width=width - left * 2 if self._compact else 260)
        self.coords("hint", left, 306 if self._compact else 223)
        self.itemconfigure("hint", width=width - left * 2 if self._compact else round(width * 0.62))
        self._center = (width / 2, 195) if self._compact else (width * 0.80, height * 0.49)
        self._base = 32 if self._compact else min(70, width * 0.10)
        self._gradient(width, height)
        self.animate(time.monotonic(), self.level)

    def _gradient(self, width, height):
        y, x = np.ogrid[:height, :width]
        cx, cy = self._center
        violet = np.exp(-3.2 * (((x - cx) / max(width * .50, 1)) ** 2 + ((y - cy) / height) ** 2))
        rose = np.exp(-5 * (((x - width) / max(width * .65, 1)) ** 2 + (y / height) ** 2))
        pixels = (np.array([24, 22, 44]) + violet[..., None] * [33, 22, 62]
                  + rose[..., None] * [38, 12, 16]).astype(np.uint8)
        data = f"P6\n{width} {height}\n255\n".encode("ascii") + pixels.tobytes()
        self._image = tk.PhotoImage(master=self, data=data, format="PPM")
        self.itemconfigure(self._shape, image=self._image)

    def set_state(self, state, button, hint):
        self.state = state
        self.record.configure(text=button, style="Stop.TButton" if state in ("listen", "think", "speak") else "Record.TButton")
        self.itemconfigure("hint", text=hint)

    def animate(self, now, level):
        self.level = level
        cx, cy = self._center
        if not cx or not self.winfo_ismapped():
            return
        color = STATE_COLORS.get(self.state, ACCENT)
        if self.state == "ready":
            color = blend(ACCENT, PINK, .3)
        pulse = math.sin(now * 4) if self.motion and self.state == "listen" else 0
        radius = self._base + pulse * 2 + level * 9
        for name, factor, gain, width in (("outer", 1.42, .22, 1), ("middle", 1.20, .38, 2),
                                          ("core", 1.0, .78, 2)):
            size = radius * factor
            self.coords(name, cx - size, cy - size, cx + size, cy + size)
            self.itemconfigure(name, outline=blend("#382e64", color, gain), width=width,
                               fill=blend("#32254d", color, .22) if name == "core" else "")
        size = radius * 1.20
        self.coords("arc", cx - size, cy - size, cx + size, cy + size)
        self.itemconfigure("arc", start=(now * 195) % 360 if self.motion else 35,
                           extent=95, outline=color, state="normal" if self.state == "think" else "hidden")
        for index, bar in enumerate(self._bars):
            x = cx + (index - 3) * radius * .19
            pattern = (0.30, 0.54, 0.81, 1.0, 0.75, 0.52, 0.26)[index]
            beat = abs(math.sin(now * 9 + index * .72)) if self.motion and level else .5
            size = radius * pattern * (.43 + level * (.20 + .28 * beat))
            self.coords(bar, x, cy - size, x, cy + size)
            self.itemconfigure(bar, fill=blend(color, GREEN if self.state == "speak" else "#fff0ff", .38))


class Waveform(tk.Canvas):
    def __init__(self, parent, *, motion: bool):
        super().__init__(parent, width=1, height=58, bg=CARD, highlightthickness=0)
        self.motion = motion
        self.peaks: tuple[float, ...] = ()
        self.since = 0.0
        self.playback: tuple[float, float, tuple[float, ...]] | None = None
        self.lines = [self.create_line(0, 0, 0, 0, width=3, capstyle="round") for _ in range(44)]
        self.bind("<Configure>", lambda _e: self.draw(time.monotonic()))

    def reveal(self, peaks):
        self.peaks = peaks
        self.since = time.monotonic()

    def draw(self, now, level=0.0, state="ready"):
        if not self.winfo_ismapped():
            return
        width, height = self.winfo_width(), self.winfo_height()
        count = len(self.lines)
        growth = min(1, max(0, (now - self.since) / .44)) if self.motion else 1
        played = -1
        peaks = self.peaks
        if state == "speak" and self.playback:
            start, duration, peaks = self.playback
            played = (time.perf_counter() - start) / max(.01, duration)
            growth = 1
        for i, bar in enumerate(self.lines):
            x = (i + .5) * width / count
            amplitude = peaks[i] if peaks else .07 + .055 * abs(math.sin(i * 1.7))
            color = blend(ACCENT, PINK, i / count)
            if state == "listen" and level > .025:
                phase = now * 8 if self.motion else 0
                amplitude = level * (.32 + .62 * abs(math.sin(phase + i * .44)))
                color = PINK
            elif state == "think":
                phase = now * 5 if self.motion else 1
                amplitude = .07 + .17 * abs(math.sin(phase - i * .23)) ** 5
                color = ACCENT2
            elif i / count <= played:
                color = GREEN
            elif not peaks:
                color = BORDER
            envelope = min(1.0, growth * 1.4 - i / count * .4) if peaks else 1
            extent = 2 + amplitude * (height / 2 - 5) * max(0, envelope)
            self.coords(bar, x, height / 2 - extent, x, height / 2 + extent)
            self.itemconfigure(bar, fill=color)
