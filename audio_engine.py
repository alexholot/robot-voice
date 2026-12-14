# -*- coding: utf-8 -*-
"""Работа со звуком: устройства, запись с микрофона, вывод в кабель и наушники."""
from __future__ import annotations

import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterable

import numpy as np
import sounddevice as sd


def _com_init() -> bool:
    """WASAPI/PortAudio требует COM в каждом потоке, который открывает звук.

    Tkinter инициализирует COM только в главном потоке, поэтому фоновые
    потоки (озвучка, бипы) без этого не могут открыть устройство вывода.
    Возвращает True, если инициализация выполнена именно этим вызовом.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        hr = int(ctypes.WinDLL("ole32").CoInitializeEx(None, 0))  # COINIT_MULTITHREADED
    except Exception:
        return False
    return hr in (0, 1)


def _com_done(initialized: bool) -> None:
    if not initialized:
        return
    try:
        import ctypes
        ctypes.WinDLL("ole32").CoUninitialize()
    except Exception:
        pass


@dataclass(frozen=True)
class Device:
    index: int
    name: str
    hostapi: str
    max_input: int
    max_output: int
    default_sr: int

    @property
    def label(self) -> str:
        return f"{self.name}  [{self.hostapi}]"


@dataclass(frozen=True)
class CableRule:
    kind: str
    out_match: str
    mic_match: str
    gain: float
    title: str


# Порядок важен: сначала более предпочтительные кабели.
CABLE_RULES = (
    CableRule("vbcable", "cable input", "cable output", 1.0, "VB-CABLE"),
    CableRule("steam", "steam streaming microphone", "steam streaming microphone", 1.0 / 31.62, "Steam Streaming Microphone"),
    CableRule("voicemeeter-aux", "voicemeeter aux input", "voicemeeter aux output", 1.0, "Voicemeeter Aux"),
    CableRule("voicemeeter", "voicemeeter input", "voicemeeter output", 1.0, "Voicemeeter"),
)

_REAL_MIC_HINTS = ("microphone", "микрофон", "mic", "headset", "гарнитур")


def _hostapi_name(index: int) -> str:
    try:
        return str(sd.query_hostapis(index)["name"])
    except Exception:
        return "?"


def list_devices(wasapi_only: bool = True) -> list[Device]:
    """Список устройств. По умолчанию только WASAPI, чтобы не было дублей."""
    devices: list[Device] = []
    try:
        all_devs = sd.query_devices()
    except Exception:
        return devices

    for index, info in enumerate(all_devs):
        inp = int(info.get("max_input_channels", 0))
        out = int(info.get("max_output_channels", 0))
        if inp <= 0 and out <= 0:
            continue
        host = _hostapi_name(int(info.get("hostapi", 0)))
        devices.append(
            Device(
                index=index,
                name=str(info.get("name", "?")).strip(),
                hostapi=host,
                max_input=inp,
                max_output=out,
                default_sr=int(float(info.get("default_samplerate", 48000)) or 48000),
            )
        )

    if wasapi_only:
        wasapi = [d for d in devices if "wasapi" in d.hostapi.lower()]
        if wasapi:
            devices = wasapi
    return devices


def inputs(devices: Iterable[Device]) -> list[Device]:
    return sorted((d for d in devices if d.max_input > 0), key=lambda d: d.name.lower())


def outputs(devices: Iterable[Device]) -> list[Device]:
    return sorted(
        (d for d in devices if d.max_output > 0),
        key=lambda d: (0 if _rule_for_output(d.name) else 1, d.name.lower()),
    )


def _rule_for_output(name: str) -> CableRule | None:
    low = name.lower()
    for rule in CABLE_RULES:
        if rule.out_match in low:
            return rule
    return None


def virtual_info(devices: Iterable[Device], out_device: Device | None) -> tuple[CableRule, str] | None:
    """Для выбранного выхода находит правило кабеля и имя микрофона для Discord/игр."""
    if out_device is None:
        return None
    rule = _rule_for_output(out_device.name)
    if rule is None:
        return None
    mic = None
    for dev in devices:
        if dev.max_input > 0 and rule.mic_match in dev.name.lower():
            mic = dev.name
            break
    return rule, mic or "?"


def output_gain(out_device: Device | None) -> float:
    """Усиление, чтобы уровень на виртуальном микрофоне был нормальным."""
    if out_device is None:
        return 1.0
    rule = _rule_for_output(out_device.name)
    return rule.gain if rule else 1.0


def preferred_input(devices: Iterable[Device]) -> Device | None:
    devs = inputs(devices)
    if not devs:
        return None
    try:
        default_index = int(sd.default.device[0])
        if default_index >= 0:
            info = sd.query_devices(default_index)
            name = str(info["name"]).strip()
            host = _hostapi_name(int(info["hostapi"]))
            for dev in devs:
                if dev.name == name and dev.hostapi == host:
                    if not _rule_for_output(dev.name):
                        return dev
    except Exception:
        pass
    # системный микрофон, а не виртуальный
    real = [
        d for d in devs
        if not _rule_for_output(d.name)
        and not any(x in d.name.lower() for x in ("cable output", "voicemeeter", "steam streaming microphone"))
    ]
    if real:
        for dev in real:
            if any(h in dev.name.lower() for h in _REAL_MIC_HINTS):
                return dev
        return real[0]
    return devs[0]


def preferred_monitor(devices: Iterable[Device]) -> Device | None:
    outs = [d for d in outputs(devices) if not _rule_for_output(d.name)]
    if not outs:
        return None
    try:
        default_index = int(sd.default.device[1])
        if default_index >= 0:
            info = sd.query_devices(default_index)
            name = str(info["name"]).strip()
            host = _hostapi_name(int(info["hostapi"]))
            for dev in outs:
                if dev.name == name and dev.hostapi == host:
                    return dev
    except Exception:
        pass
    return outs[0]


def preferred_cable(devices: Iterable[Device]) -> tuple[Device, CableRule] | None:
    outs = [d for d in devices if d.max_output > 0]
    for rule in CABLE_RULES:
        for dev in outs:
            if rule.out_match in dev.name.lower():
                return dev, rule
    return None


def find_device(devices: Iterable[Device], ref: dict | None, kind: str) -> Device | None:
    """Ищет устройство по сохранённому имени, а не по индексу (индексы меняются)."""
    devs = [d for d in devices if (d.max_input > 0 if kind == "input" else d.max_output > 0)]
    if ref:
        name = str(ref.get("name", ""))
        host = str(ref.get("hostapi", ""))
        for dev in devs:
            if dev.name == name and dev.hostapi == host:
                return dev
        for dev in devs:
            if dev.name == name:
                return dev
    return None


def resample_linear(x: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(x) == 0:
        return x.astype(np.float32, copy=False)
    n_out = max(1, int(round(len(x) * dst_sr / src_sr)))
    src_x = np.arange(len(x), dtype=np.float64)
    dst_x = np.linspace(0.0, len(x) - 1.0, n_out)
    return np.interp(dst_x, src_x, x).astype(np.float32)


def change_tempo(audio: np.ndarray, sr: int, rate: float) -> np.ndarray:
    """Меняет длительность без изменения высоты тона (FFmpeg atempo)."""
    if rate == 1.0 or not len(audio):
        return audio
    import av

    graph = av.filter.Graph()
    parts = []
    # Для коротких звуков фильтру может не хватить данных для окна анализа.
    min_samples = sr // 10
    data = np.asarray(audio, dtype=np.float32)
    if len(data) < min_samples:
        data = np.pad(data, (0, min_samples - len(data)))
    for offset in range(0, len(data), 4096):
        block = np.ascontiguousarray(data[None, offset:offset + 4096])
        frame = av.AudioFrame.from_ndarray(block, format="fltp", layout="mono")
        frame.sample_rate = sr
        if offset == 0:
            source = graph.add_abuffer(sample_rate=sr, format="fltp", layout="mono")
            tempo = graph.add("atempo", str(rate))
            source.link_to(tempo)
            tempo.link_to(graph.add("abuffersink"))
            graph.configure()
        graph.push(frame)
        while True:
            try:
                parts.append(graph.pull().to_ndarray().ravel())
            except av.error.BlockingIOError:
                break
    graph.push(None)
    while True:
        try:
            parts.append(graph.pull().to_ndarray().ravel())
        except av.error.EOFError:
            break
    if not parts:
        return audio
    adjusted = np.concatenate(parts)
    return adjusted[:round(len(audio) / rate)] if len(audio) < min_samples else adjusted


def trim_silence(audio: np.ndarray, sr: int) -> np.ndarray:
    """Убирает тишину по краям, чтобы не гонять её в распознавание."""
    if len(audio) == 0:
        return audio
    frame = max(1, int(sr * 0.02))
    count = len(audio) // frame
    if count < 2:
        return audio
    frames = audio[: count * frame].reshape(count, frame)
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    peak = float(np.max(np.abs(audio)))
    if peak < 0.008:
        return np.array([], dtype=np.float32)
    threshold = max(0.004, min(0.05, peak * 0.06))
    loud = np.where(rms > threshold)[0]
    if len(loud) == 0:
        return np.array([], dtype=np.float32)
    start = max(0, loud[0] - 5) * frame
    end = min(len(audio), (loud[-1] + 6) * frame)
    return audio[start:end].astype(np.float32, copy=False)


class Recorder:
    """Непрерывный поток с микрофона + кольцевой буфер для старта записи без обрезки."""

    def __init__(self, max_seconds: float = 30.0, on_limit: Callable[[], None] | None = None):
        self.max_seconds = max_seconds
        self.on_limit = on_limit
        self.stream: sd.InputStream | None = None
        self.device: int | None = None
        self.sr = 48000
        self.channels = 1
        self._lock = threading.Lock()
        self._preroll: deque[np.ndarray] = deque()
        self._preroll_samples = 0
        self._preroll_max = int(0.35 * 48000)
        self._rec: list[np.ndarray] = []
        self._samples = 0
        self._max_samples = int(max_seconds * 48000)
        self._recording = False
        self._level = 0.0
        self.last_status = ""
        # поток кадров для непрерывного слушания (real-time)
        self.frame_sink: Callable[[np.ndarray, int], None] | None = None

    # --- открытие/закрытие ---
    def open(self, device: int) -> None:
        self.close()
        info = sd.query_devices(device)
        if int(info["max_input_channels"]) <= 0:
            raise RuntimeError("У выбранного устройства нет входа")
        default_sr = int(float(info["default_samplerate"]) or 48000)
        sample_rates: list[int] = []
        for sr in (default_sr, 48000, 44100, 32000, 16000):
            if sr > 0 and sr not in sample_rates:
                sample_rates.append(sr)
        max_ch = max(1, int(info["max_input_channels"]))
        last_error: Exception | None = None
        for sr in sample_rates:
            for ch in (1, 2):
                if ch > max_ch:
                    continue
                stream = None
                try:
                    sd.check_input_settings(device=device, channels=ch, samplerate=sr, dtype="float32")
                    stream = sd.InputStream(
                        device=device,
                        channels=ch,
                        samplerate=sr,
                        dtype="float32",
                        blocksize=0,
                        callback=self._callback,
                    )
                    self.sr = sr
                    self._preroll_max = int(0.35 * sr)
                    stream.start()
                except Exception as exc:  # пробуем следующий вариант
                    last_error = exc
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                    continue
                self.stream = stream
                self.device = device
                self.sr = sr
                self.channels = ch
                self._preroll_max = int(0.35 * sr)
                self._max_samples = int(self.max_seconds * sr)
                return
        raise RuntimeError(f"Не удалось открыть микрофон: {last_error}")

    def close(self) -> None:
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        self.device = None
        self._recording = False
        self._level = 0.0
        with self._lock:
            self._rec = []
            self._samples = 0
            self._preroll.clear()
            self._preroll_samples = 0

    @property
    def is_open(self) -> bool:
        return self.stream is not None

    @property
    def recording(self) -> bool:
        return self._recording

    @property
    def level(self) -> float:
        return self._level

    # --- запись ---
    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            self.last_status = str(status)
        if frames <= 0:
            return
        mono = indata[:, 0].copy()
        rms = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)))
        self._level = max(rms, self._level * 0.72)

        if self.frame_sink is not None:
            try:
                self.frame_sink(mono, self.sr)
            except Exception:
                pass

        hit_limit = False
        with self._lock:
            self._preroll.append(mono)
            self._preroll_samples += len(mono)
            while self._preroll_samples > self._preroll_max and len(self._preroll) > 1:
                old = self._preroll.popleft()
                self._preroll_samples -= len(old)
            if self._recording:
                self._rec.append(mono)
                self._samples += len(mono)
                if self._samples >= self._max_samples:
                    self._recording = False
                    hit_limit = True

        if hit_limit and self.on_limit is not None:
            try:
                self.on_limit()
            except Exception:
                pass

    def start(self) -> None:
        if self.stream is None:
            raise RuntimeError("Микрофон не открыт")
        with self._lock:
            self._rec = list(self._preroll)
            self._samples = sum(len(b) for b in self._rec)
            self._recording = True

    def stop(self) -> tuple[np.ndarray, int]:
        with self._lock:
            self._recording = False
            blocks = self._rec
            self._rec = []
            self._samples = 0
        if not blocks:
            return np.array([], dtype=np.float32), self.sr
        return np.concatenate(blocks).astype(np.float32, copy=False), self.sr


def make_tone(freq: float = 880.0, ms: float = 60.0, sr: int = 48000, volume: float = 0.10) -> np.ndarray:
    count = max(1, int(sr * ms / 1000.0))
    t = np.arange(count, dtype=np.float32) / float(sr)
    tone = (volume * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    fade = max(1, int(sr * 0.008))
    if count > 2 * fade:
        tone[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        tone[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    return tone


def _supported_output(device: int, preferred_sr: int) -> tuple[int, int]:
    """Возвращает (частота, каналы), которые устройство реально принимает."""
    info = sd.query_devices(device)
    max_ch = max(1, int(info["max_output_channels"]))
    rates: list[int] = []
    for sr in (preferred_sr, 48000, 44100, 32000, 24000, 22050, 16000, int(float(info["default_samplerate"]) or 0)):
        if sr > 0 and sr not in rates:
            rates.append(sr)
    channel_variants = [2, 1] if max_ch >= 2 else [1]
    for sr in rates:
        for ch in channel_variants:
            try:
                sd.check_output_settings(device=device, samplerate=sr, channels=ch, dtype="float32")
                return sr, ch
            except Exception:
                continue
    return int(float(info["default_samplerate"]) or 48000), (2 if max_ch >= 2 else 1)


class _Playback:
    """Один поток вывода: PortAudio сам забирает данные из памяти."""

    def __init__(self, data: np.ndarray, channels: int):
        self.data = data
        self.channels = channels
        self.pos = 0
        self.done = threading.Event()
        self.error = ""
        self.underflows = 0

    def callback(self, outdata, frames, time_info, status):
        try:
            if status.output_underflow:
                self.underflows += 1
            pos = self.pos
            if pos >= len(self.data):
                outdata.fill(0.0)
                self.done.set()
                return
            take = min(frames, len(self.data) - pos)
            outdata[:take, :] = self.data[pos:pos + take, None]
            if take < frames:
                outdata[take:, :] = 0.0
            self.pos = pos + take
            if self.pos >= len(self.data):
                self.done.set()
        except Exception as exc:  # нельзя ронять аудиопоток
            self.error = str(exc)
            try:
                outdata.fill(0.0)
            except Exception:
                pass
            self.done.set()


class Player:
    """Проигрывает звук сразу в несколько устройств (кабель + наушники).

    Использует callback-потоки, а не write(): так буфер заполняется ровно
    с частотой устройства и звук не «запинается», даже если устройств два.
    """

    def __init__(self):
        self._stop = threading.Event()
        self._playing = False
        self._lock = threading.Lock()
        self._output_lock = threading.Lock()

    @property
    def playing(self) -> bool:
        return self._playing

    def stop(self) -> None:
        with self._lock:
            self._stop.set()

    def play(self, audio: np.ndarray, sr: int, targets: list[tuple[int, float]], normalize: bool = True,
             *, cancel: threading.Event | None = None, fast: bool = False,
             on_audio: Callable[[float], None] | None = None) -> list[str]:
        """targets: [(device_index, gain)]. Возвращает список ошибок по устройствам."""
        if not len(audio) or sr <= 0:
            return ["Пустой или некорректный звук"]
        with self._lock:
            if cancel is not None and cancel.is_set():
                return []
            self._stop.set()
            self._stop = threading.Event()
            stop_event = self._stop
            self._playing = True
        try:
            with self._output_lock:
                return self._play(audio, sr, targets, normalize, stop_event, cancel, fast, on_audio)
        finally:
            with self._lock:
                if self._stop is stop_event:
                    self._playing = False

    def _play(self, audio, sr, targets, normalize, stop_event, cancel, fast, on_audio) -> list[str]:
        def stopped() -> bool:
            return stop_event.is_set() or (cancel is not None and cancel.is_set())

        errors: list[str] = []
        streams: list[tuple[_Playback, sd.OutputStream, str]] = []
        if stopped():
            return []
        audio = np.array(audio, dtype=np.float32, copy=True)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if normalize:
            peak = float(np.max(np.abs(audio)))
            if peak > 1e-6:
                audio = audio * (0.85 / peak)
        fade = max(1, int(sr * 0.01))
        if len(audio) > 2 * fade:
            audio[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
            audio[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)

        com_ready = _com_init()
        try:
            for device, gain in targets:
                if stopped():
                    return errors
                name = "?"
                last_error: Exception | None = None
                try:
                    name = str(sd.query_devices(device)["name"])
                    out_sr, channels = _supported_output(device, sr)
                    data = resample_linear(audio, sr, out_sr)
                    data = np.clip(data * float(gain), -1.0, 1.0).astype(np.float32)
                    # Небольшая тишина в начале/конце: устройство успевает
                    # открыться, а последний слог не обрезается.
                    start_pad = 0.025 if fast else 0.05
                    pad_start = np.zeros(max(1, int(out_sr * start_pad)), dtype=np.float32)
                    pad_end = np.zeros(max(1, int(out_sr * (0.10 if fast else 0.15))), dtype=np.float32)
                    data = np.concatenate([pad_start, data, pad_end])

                    for latency in (("low", 0.18, None) if fast else (0.18, None, None)):
                        if stopped():
                            return errors
                        stream = None
                        try:
                            playback = _Playback(data, channels)
                            kwargs = dict(
                                device=device,
                                samplerate=out_sr,
                                channels=channels,
                                dtype="float32",
                                callback=playback.callback,
                            )
                            if latency is not None:
                                kwargs["latency"] = latency
                            stream = sd.OutputStream(**kwargs)
                            if stopped():
                                stream.close()
                                return errors
                            stream.start()
                            streams.append((playback, stream, name))
                            last_error = None
                            break
                        except Exception as exc:
                            last_error = exc
                            if stream is not None:
                                try:
                                    stream.close()
                                except Exception:
                                    pass
                            stop_event.wait(0.06)
                    if last_error is not None:
                        errors.append(f"{name}: {last_error}")
                    elif len(streams) == 1 and on_audio is not None and not stopped():
                        on_audio(time.perf_counter() + float(streams[0][1].latency) + start_pad)
                except Exception as exc:
                    errors.append(f"{name}: {exc}")

            if not streams:
                return errors or ["Нет доступных устройств вывода"]

            deadline = time.monotonic() + max(1.0, len(audio) / sr) + 8.0
            while True:
                if all(item[0].done.is_set() for item in streams):
                    break
                if stopped() or stop_event.wait(0.02):
                    break
                if time.monotonic() > deadline:
                    errors.append("Вывод звука завис — попробуй другое устройство мониторинга.")
                    break
        finally:
            for playback, stream, name in streams:
                if playback.error:
                    errors.append(f"{name}: {playback.error}")
                elif playback.underflows > 5:
                    errors.append(
                        f"{name}: звук прерывался ({playback.underflows} раз) — "
                        "устройство не успевает. Попробуй другую частоту или устройство мониторинга."
                    )
                try:
                    if stopped():
                        stream.abort()
                    else:
                        stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            _com_done(com_ready)
        return errors


def play_once(audio: np.ndarray, sr: int, device: int, gain: float = 1.0) -> None:
    """Короткий звук (бип) на одно устройство, в отдельном потоке."""
    def run() -> None:
        com_ready = _com_init()
        stream = None
        try:
            out_sr, channels = _supported_output(device, sr)
            stream = sd.OutputStream(device=device, samplerate=out_sr, channels=channels, dtype="float32")
            stream.start()
            data = np.clip(resample_linear(audio, sr, out_sr) * gain, -1.0, 1.0).astype(np.float32)
            stream.write(np.repeat(data[:, None], channels, axis=1))
        except Exception:
            pass
        finally:
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            _com_done(com_ready)

    threading.Thread(target=run, daemon=True).start()
