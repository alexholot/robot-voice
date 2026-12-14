# -*- coding: utf-8 -*-
"""Распознавание речи: GigaAM и Whisper (локально), Google (онлайн), Vosk (офлайн)."""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

import numpy as np

from audio_engine import resample_linear
from config import models_dir

SAMPLE_RATE = 16000


class STTError(Exception):
    pass


# Модели GigaAM через ONNX (без torch). Имя в onnx-asr -> размер и подпись.
GIGAAM_MODELS: dict[str, tuple[str, str]] = {
    "v4-e2e-rnnt": ("gigaam-v4-e2e-rnnt", "GigaAM v4 E2E RNN-T, пунктуация"),
    "v3-e2e-rnnt": ("gigaam-v3-e2e-rnnt", "GigaAM v3 E2E RNN-T, пунктуация"),
}
GIGAAM_LANGS = {"ru", "en"}


# Модели Whisper: точность против скорости и размера загрузки.
WHISPER_SIZES: dict[str, str] = {
    "small": "~490 МБ",
    "medium": "~1.5 ГБ",
    "large-v3-turbo": "~1.6 ГБ",
}
# Подсказка для модели: русская пунктуация и живые слова вроде смеха.
WHISPER_PROMPT_RU = (
    "Привет! Как дела? Ахаха, ну ты даёшь, конечно. Всё нормально, спасибо, бро."
)


VOSK_MODELS: dict[str, tuple[str, str]] = {
    "ru": (
        "vosk-model-small-ru-0.22",
        "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip",
    ),
    "en": (
        "vosk-model-small-en-us-0.15",
        "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip",
    ),
}


def _pcm16(audio: np.ndarray, sr: int) -> bytes:
    data = resample_linear(np.asarray(audio, dtype=np.float32), sr, SAMPLE_RATE)
    if len(data) == 0:
        return b""
    return (np.clip(data, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def _clean_text(text: str) -> str:
    text = " ".join(str(text).split())
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    if text[-1] not in ".!?…,;:-":
        text += "."
    return text


def _gigaam_complete(path: Path) -> bool:
    """Проверяет наличие всех частей модели до загрузки в ONNX Runtime."""
    required = (("*encoder*.int8.onnx", 200_000_000), ("*decoder*.int8.onnx", 1_000_000),
                ("*joint*.int8.onnx", 500_000), ("*vocab.txt", 1024), ("config.json", 2))
    try:
        return all(any(file.stat().st_size >= minimum for file in path.glob(pattern))
                   for pattern, minimum in required)
    except OSError:
        return False


def _google(audio: np.ndarray, sr: int, lang: str) -> str:
    import speech_recognition as sr_mod

    pcm = _pcm16(audio, sr)
    if not pcm:
        return ""
    recognizer = sr_mod.Recognizer()
    recognizer.operation_timeout = 25
    data = sr_mod.AudioData(pcm, SAMPLE_RATE, 2)
    try:
        return _clean_text(recognizer.recognize_google(data, language=lang))
    except sr_mod.UnknownValueError:
        return ""
    except sr_mod.RequestError as exc:
        raise STTError(
            "Google не смог распознать речь (нет интернета или сервис недоступен). "
            "Попробуй движок Vosk в настройках."
        ) from exc
    except Exception as exc:
        raise STTError(f"Ошибка распознавания Google: {exc}") from exc


class GigaAMEngine:
    """GigaAM v3/v4 через ONNX: маленькая, быстрая, с пунктуацией, без torch."""

    def __init__(
        self,
        size: str,
        log: Callable[[str, str], None],
        progress: Callable[[int], None],
    ):
        self.size = size if size in GIGAAM_MODELS else "v4-e2e-rnnt"
        self.log = log
        self.progress = progress
        self.model = None
        self._load_lock = threading.Lock()
        self._run_lock = threading.Lock()

    def _model_path(self) -> Path:
        return models_dir() / "gigaam" / self.size

    def _ensure_loaded(self) -> None:
        if self.model is not None:
            return
        with self._load_lock:
            if self.model is not None:
                return
            try:
                import onnx_asr
            except Exception as exc:
                raise STTError(
                    "Модуль onnx-asr не установлен. Запусти install.bat "
                    "или выбери Whisper в поле «Распознавание»."
                ) from exc

            name, title = GIGAAM_MODELS[self.size]
            path = self._model_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            # onnx-asr скачивает только в несуществующую папку, иначе читает локально.
            # Недокачанную или пустую папку убираем, чтобы модель скачалась заново.
            if path.exists() and not _gigaam_complete(path):
                try:
                    shutil.rmtree(path, ignore_errors=True)
                except Exception:
                    pass
            self.log(
                "info",
                f"Загружаю {title}. Если модели ещё нет — она скачается один раз (~240 МБ).",
            )
            self.progress(5)
            started = time.time()
            try:
                self.model = onnx_asr.load_model(
                    name,
                    path=str(path),
                    quantization="int8",
                )
            except Exception as exc:
                self.progress(0)
                raise STTError(
                    "Не удалось загрузить GigaAM. Проверь интернет (нужен только "
                    f"первый раз) или выбери Whisper. Причина: {exc}"
                ) from exc
            self.progress(100)
            self.log("good", f"GigaAM готова за {time.time() - started:.0f} с.")

    def transcribe(self, audio: np.ndarray, sr: int, lang: str) -> str:
        prefix = (lang or "ru").split("-")[0].lower() or "ru"
        if prefix not in GIGAAM_LANGS:
            raise STTError(
                "GigaAM понимает русский и английский. Для другого языка "
                "выбери Whisper или Google."
            )
        self._ensure_loaded()
        data = resample_linear(np.asarray(audio, dtype=np.float32), sr, SAMPLE_RATE)
        if len(data) < SAMPLE_RATE // 5:
            return ""
        try:
            with self._run_lock:
                text = self.model.recognize(
                    np.ascontiguousarray(data, dtype=np.float32),
                    sample_rate=SAMPLE_RATE,
                    language=prefix,
                )
        except Exception as exc:
            raise STTError(f"GigaAM не смог распознать: {exc}") from exc
        return _clean_text(text)


class VoskEngine:
    def __init__(
        self,
        lang_prefix: str,
        log: Callable[[str, str], None],
        progress: Callable[[int], None],
    ):
        if lang_prefix not in VOSK_MODELS:
            raise STTError(
                "Офлайн-движок Vosk сейчас поддерживает русский и английский. "
                "Для этого языка выбери Google."
            )
        self.lang_prefix = lang_prefix
        self.log = log
        self.progress = progress
        self.model = None

    def _model_path(self) -> Path:
        name, _url = VOSK_MODELS[self.lang_prefix]
        return models_dir() / name

    def _ensure_model(self) -> Path:
        name, url = VOSK_MODELS[self.lang_prefix]
        path = models_dir() / name
        if (path / "am" / "final.mdl").exists():
            return path

        # недокачанную или недорисованную папку убираем
        if path.exists():
            try:
                shutil.rmtree(path, ignore_errors=True)
            except Exception:
                pass

        self.log("info", f"Скачиваю офлайн-модель Vosk ({name}, ~50 МБ)…")
        zip_path = models_dir() / f"{name}.zip"
        part_path = models_dir() / f"{name}.zip.part"
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "RobotVoice/1.0"})
            with urllib.request.urlopen(request, timeout=60) as response, part_path.open("wb") as fh:
                total = int(response.headers.get("Content-Length") or 0)
                done = 0
                last_percent = -10
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if total:
                        percent = int(done * 100 / total)
                        if percent >= last_percent + 5:
                            last_percent = percent
                            self.progress(percent)
            part_path.replace(zip_path)
        except Exception as exc:
            try:
                part_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise STTError(
                "Не удалось скачать модель Vosk. Проверь интернет или выбери Google."
            ) from exc

        self.log("info", "Распаковываю модель Vosk…")
        try:
            with zipfile.ZipFile(zip_path) as archive:
                archive.extractall(models_dir())
        except Exception as exc:
            raise STTError(f"Не удалось распаковать модель Vosk: {exc}") from exc
        finally:
            try:
                zip_path.unlink(missing_ok=True)
            except Exception:
                pass

        if not path.exists():
            candidates = [p for p in models_dir().iterdir() if p.is_dir() and p.name == name]
            if not candidates:
                raise STTError("Модель Vosk распаковалась не туда. Удали папку models и попробуй снова.")
        self.log("good", "Модель Vosk готова.")
        return path

    def _ensure_loaded(self):
        if self.model is not None:
            return
        try:
            import vosk
        except Exception as exc:
            raise STTError("Модуль vosk не установлен. Запусти install.bat.") from exc
        path = self._ensure_model()
        self.log("info", "Загружаю модель Vosk в память…")
        started = time.time()
        try:
            vosk.SetLogLevel(-1)
            self.model = vosk.Model(str(path))
        except Exception as exc:
            raise STTError(f"Не удалось загрузить модель Vosk: {exc}") from exc
        self.log("info", f"Vosk загружен за {time.time() - started:.1f} с.")

    def transcribe(self, audio: np.ndarray, sr: int) -> str:
        self._ensure_loaded()
        import vosk

        pcm = _pcm16(audio, sr)
        if not pcm:
            return ""
        recognizer = vosk.KaldiRecognizer(self.model, SAMPLE_RATE)
        recognizer.SetWords(False)
        parts: list[str] = []
        step = SAMPLE_RATE * 2  # по 1 секунде
        for start in range(0, len(pcm), step * 2):
            chunk = pcm[start:start + step * 2]
            if recognizer.AcceptWaveform(chunk):
                result = json.loads(recognizer.Result())
                if result.get("text"):
                    parts.append(result["text"])
        final = json.loads(recognizer.FinalResult())
        if final.get("text"):
            parts.append(final["text"])
        return _clean_text(" ".join(parts))


class WhisperEngine:
    """Whisper через faster-whisper: локально, без интернета после загрузки модели."""

    def __init__(
        self,
        size: str,
        log: Callable[[str, str], None],
        progress: Callable[[int], None],
    ):
        self.size = size if size in WHISPER_SIZES else "small"
        self.log = log
        self.progress = progress
        self.model = None
        self.device = "cpu"

    @staticmethod
    def _cuda_ready() -> bool:
        """GPU есть, но без cuBLAS/cuDNN CTranslate2 упадёт — проверяем DLL заранее."""
        try:
            from ctranslate2 import get_supported_compute_types

            if not get_supported_compute_types("cuda"):
                return False
        except Exception:
            return False
        if os.name != "nt":
            return True
        import ctypes

        for dll in ("cublas64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll"):
            try:
                ctypes.WinDLL(dll)
            except OSError:
                return False
        return True

    def _ensure_loaded(self) -> None:
        if self.model is not None:
            return
        try:
            from faster_whisper import WhisperModel
        except Exception as exc:
            raise STTError(
                "Модуль faster-whisper не установлен. Запусти install.bat "
                "(или выбери Google в поле «Распознавание»)."
            ) from exc

        root = models_dir() / "whisper"
        root.mkdir(parents=True, exist_ok=True)
        size_hint = WHISPER_SIZES.get(self.size, "")
        self.log(
            "info",
            f"Загружаю Whisper «{self.size}» ({size_hint}). Первый раз модель скачается — это один раз.",
        )
        self.progress(5)
        started = time.time()
        last_error: Exception | None = None
        devices: list[tuple[str, str]] = []
        if self._cuda_ready():
            devices.append(("cuda", "float16"))
        devices.append(("cpu", "int8"))
        for device, compute in devices:
            try:
                self.model = WhisperModel(
                    self.size,
                    device=device,
                    compute_type=compute,
                    download_root=str(root),
                    cpu_threads=max(4, (os.cpu_count() or 4)),
                )
                self.device = device
                break
            except Exception as exc:
                last_error = exc
                continue
        if self.model is None:
            self.progress(0)
            raise STTError(f"Не удалось загрузить Whisper: {last_error}")
        self.progress(100)
        self.log("good", f"Whisper «{self.size}» готов за {time.time() - started:.0f} с ({self.device}).")

    def _run(self, data: np.ndarray, prefix: str, prompt: str | None) -> str:
        segments, _info = self.model.transcribe(
            data,
            language=prefix,
            task="transcribe",
            beam_size=5,
            best_of=5,
            temperature=0.0,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 250, "speech_pad_ms": 120},
            condition_on_previous_text=False,
            initial_prompt=prompt,
            without_timestamps=True,
        )
        return " ".join(segment.text.strip() for segment in segments)

    def transcribe(self, audio: np.ndarray, sr: int, lang: str) -> str:
        self._ensure_loaded()
        data = resample_linear(np.asarray(audio, dtype=np.float32), sr, SAMPLE_RATE)
        if len(data) < SAMPLE_RATE // 5:
            return ""
        prefix = (lang or "ru").split("-")[0].lower() or "ru"
        prompt = WHISPER_PROMPT_RU if prefix == "ru" else None
        try:
            text = self._run(data, prefix, prompt)
        except Exception as exc:
            if self.device == "cuda":
                # видеокарта не потянула — один раз перезапускаем на процессоре
                self.log("warn", "Whisper: GPU не сработал, переключаюсь на процессор.")
                self.model = None
                try:
                    from faster_whisper import WhisperModel

                    self.model = WhisperModel(
                        self.size,
                        device="cpu",
                        compute_type="int8",
                        download_root=str(models_dir() / "whisper"),
                        cpu_threads=max(4, (os.cpu_count() or 4)),
                    )
                    self.device = "cpu"
                    text = self._run(data, prefix, prompt)
                except Exception as retry_exc:
                    raise STTError(f"Whisper не смог распознать: {retry_exc}") from retry_exc
            else:
                raise STTError(f"Whisper не смог распознать: {exc}") from exc
        return _clean_text(text)



class SpeechToText:
    def __init__(self, log: Callable[[str, str], None], progress: Callable[[int], None]):
        self.log = log
        self.progress = progress
        self._vosk: dict[str, VoskEngine] = {}
        self._whisper: dict[str, WhisperEngine] = {}
        self._gigaam: dict[str, GigaAMEngine] = {}
        self._cache_lock = threading.Lock()
        self._transcribe_lock = threading.Lock()

    def _gigaam_engine(self, model: str) -> GigaAMEngine:
        key = model if model in GIGAAM_MODELS else "v4-e2e-rnnt"
        with self._cache_lock:
            if key not in self._gigaam:
                self._gigaam[key] = GigaAMEngine(key, self.log, self.progress)
            return self._gigaam[key]

    def prepare(self, engine: str, lang: str, gigaam_model: str) -> None:
        """Прогревает уже скачанную GigaAM без фоновой загрузки из интернета."""
        if engine != "gigaam" or lang.split("-")[0].lower() not in GIGAAM_LANGS:
            return
        gigaam = self._gigaam_engine(gigaam_model)
        if _gigaam_complete(gigaam._model_path()):
            gigaam._ensure_loaded()

    def transcribe(
        self,
        audio: np.ndarray,
        sr: int,
        engine: str,
        lang: str,
        whisper_model: str = "small",
        gigaam_model: str = "v4-e2e-rnnt",
        *, cancel: threading.Event | None = None,
    ) -> str:
        with self._transcribe_lock:
            if cancel is not None and cancel.is_set():
                return ""
            return self._transcribe(audio, sr, engine, lang, whisper_model, gigaam_model)

    def _transcribe(self, audio, sr, engine, lang, whisper_model, gigaam_model) -> str:
        if sr <= 0:
            raise STTError("Некорректная частота записи.")
        audio = np.asarray(audio, dtype=np.float32)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if not len(audio):
            return ""
        if not np.isfinite(audio).all():
            raise STTError("Запись содержит некорректные звуковые данные.")
        engine = str(engine or "google")
        prefix = (lang or "ru").split("-")[0].lower() or "ru"
        if engine == "gigaam":
            return self._gigaam_engine(gigaam_model).transcribe(audio, sr, lang)
        if engine == "vosk":
            vosk = self._vosk.get(prefix)
            if vosk is None:
                vosk = VoskEngine(prefix, self.log, self.progress)
                self._vosk[prefix] = vosk
            return vosk.transcribe(audio, sr)
        if engine == "whisper":
            key = str(whisper_model or "small")
            whisper = self._whisper.get(key)
            if whisper is None:
                whisper = WhisperEngine(key, self.log, self.progress)
                self._whisper[key] = whisper
            return whisper.transcribe(audio, sr, lang)
        return _google(audio, sr, lang)

