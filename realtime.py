# -*- coding: utf-8 -*-
"""Непрерывное слушание: режет речь на фразы по паузам (real-time режим)."""
from __future__ import annotations

import queue
import threading
from collections import deque
from typing import Callable

import numpy as np


class RealtimeListener:
    """Слушает микрофон постоянно и отдаёт готовые фразы, когда человек замолчал.

    Порог подстраивается под фоновый шум. Пока робот говорит, слушание
    приостанавливается, чтобы он не услышал сам себя.
    """

    def __init__(
        self,
        recorder,
        on_speech: Callable[[np.ndarray, int], None],
        log: Callable[[str, str], None] | None = None,
        silence_ms: int = 600,
        min_ms: int = 320,
        max_s: float = 20.0,
        preroll_ms: int = 420,
    ):
        self.recorder = recorder
        self.on_speech = on_speech
        self.log = log or (lambda _level, _msg: None)
        self.silence_ms = max(250, int(silence_ms))
        self.min_ms = max(150, int(min_ms))
        self.max_s = max(5.0, float(max_s))
        self.preroll_ms = max(120, int(preroll_ms))

        self._frames: queue.Queue[tuple[np.ndarray, int]] = queue.Queue(maxsize=600)
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._state_lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._noise = 0.0025
        self._speaking = False
        self._voice_run = 0
        self._silence = 0
        self._active = 0
        self._utt: list[np.ndarray] = []
        self._utt_samples = 0
        self._preroll: deque[np.ndarray] = deque()
        self._preroll_samples = 0

    # --- управление ---
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._paused.clear()
        self._reset()
        self._preroll_samples = 0
        self.recorder.frame_sink = self._push
        self._thread = threading.Thread(target=self._run, name="realtime-vad", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if getattr(self.recorder, "frame_sink", None) == self._push:
            self.recorder.frame_sink = None
        thread = self._thread
        self._thread = None
        if thread is not None:
            try:
                thread.join(timeout=1.5)
            except Exception:
                pass
        self._drain()
        self._reset()

    def pause(self) -> None:
        """Не слушать, пока робот говорит (защита от эха)."""
        self._paused.set()
        with self._state_lock:
            self._drain()
            self._reset()

    def resume(self) -> None:
        with self._state_lock:
            self._drain()
            self._reset()
            self._paused.clear()

    # --- поток кадров ---
    def _push(self, mono: np.ndarray, sr: int) -> None:
        if self._stop.is_set() or self._paused.is_set():
            return
        try:
            self._frames.put_nowait((mono, sr))
        except queue.Full:
            pass

    def _drain(self) -> None:
        while True:
            try:
                self._frames.get_nowait()
            except queue.Empty:
                return

    def _reset(self) -> None:
        self._speaking = False
        self._voice_run = 0
        self._silence = 0
        self._active = 0
        self._utt = []
        self._utt_samples = 0
        self._preroll.clear()
        self._preroll_samples = 0

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                frame, sr = self._frames.get(timeout=0.12)
            except queue.Empty:
                continue
            if self._paused.is_set():
                continue
            try:
                with self._state_lock:
                    if not self._paused.is_set() and not self._stop.is_set():
                        self._process(frame, sr)
            except Exception as exc:  # noqa: BLE001
                self.log("warn", f"Real-time: сбой обработки кадра: {exc}")
                self._reset()

    def _process(self, frame: np.ndarray, sr: int) -> None:
        if frame.size == 0 or sr <= 0:
            return
        rms = float(np.sqrt(np.mean(frame.astype(np.float64) ** 2)))
        start_threshold = max(0.006, self._noise * 3.0)
        keep_threshold = max(0.0045, self._noise * 2.0)

        if not self._speaking:
            # учим уровень фона только на тихих кадрах, не на начале речи
            if rms <= max(0.0045, self._noise * 2.0):
                self._noise = 0.98 * self._noise + 0.02 * rms
            self._preroll.append(frame)
            self._preroll_samples += len(frame)
            preroll_max = int(self.preroll_ms * sr / 1000)
            while self._preroll_samples > preroll_max and len(self._preroll) > 1:
                old = self._preroll.popleft()
                self._preroll_samples -= len(old)
            if rms >= start_threshold:
                self._voice_run += len(frame)
                if self._voice_run >= int(0.05 * sr):
                    self._speaking = True
                    self._utt = list(self._preroll)
                    self._utt_samples = self._preroll_samples
                    self._active = self._voice_run
                    self._silence = 0
                    self._preroll.clear()
                    self._preroll_samples = 0
            else:
                self._voice_run = 0
            return

        self._utt.append(frame)
        self._utt_samples += len(frame)
        if rms >= keep_threshold:
            self._active += len(frame)
            self._silence = 0
        else:
            self._silence += len(frame)

        if self._silence >= int(self.silence_ms * sr / 1000):
            self._finish(sr)
        elif self._utt_samples >= int(self.max_s * sr):
            self._finish(sr)

    def _finish(self, sr: int) -> None:
        blocks, utt_samples, silence, active = self._utt, self._utt_samples, self._silence, self._active
        self._reset()
        if not blocks or active < int(self.min_ms * sr / 1000):
            return
        audio = np.concatenate(blocks).astype(np.float32, copy=False)
        # оставляем небольшой хвост тишины, остальное отрезаем
        keep = int(0.15 * sr)
        cut = utt_samples - silence + min(silence, keep)
        if 0 < cut < len(audio):
            audio = audio[:cut]
        if len(audio) < int(0.2 * sr):
            return
        try:
            self.on_speech(audio, sr)
        except Exception as exc:  # noqa: BLE001
            self.log("warn", f"Real-time: не удалось отдать фразу: {exc}")
