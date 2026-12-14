# -*- coding: utf-8 -*-
"""Настройки приложения Robot Voice."""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

APP_NAME = "RobotVoice"

DEFAULTS = {
    "input_device": None,          # {"name": ..., "hostapi": ...}
    "output_device": None,         # {"name": ..., "hostapi": ...}
    "monitor_device": None,        # {"name": ..., "hostapi": ...}
    "monitor_enabled": True,
    "volume": 100,
    "speech_rate": 1.0,
    "fast_response": False,

    "stt_engine": "gigaam",        # gigaam | whisper | google | vosk
    "stt_lang": "ru-RU",
    "whisper_model": "small",      # small | medium | large-v3-turbo
    "gigaam_model": "v4-e2e-rnnt",  # v4-e2e-rnnt | v3-e2e-rnnt
    "realtime": False,             # непрерывное слушание без клавиши
    "realtime_silence_ms": 600,    # пауза, после которой фраза считается законченной
    "realtime_min_ms": 320,        # слишком короткие звуки игнорируем
    "realtime_max_s": 20,          # принудительно режем очень длинную фразу

    "tts_provider": "google",      # google | piper_denis | piper_dmitri | piper_ruslan | piper_robot | fish_maksim | elevenlabs
    "google_voice": "female",      # legacy: старое понижение голоса, нужно только для миграции
    "tts_lang": "ru",
    "tts_tld": "ru",
    "tts_slow": False,

    "hotkey": "F8",
    "mode": "hold",                # hold | toggle

    "fish_api_key": "",
    "fish_model": "s3-pro-free",   # бесплатный тариф Fish Audio
    "fish_voice_id": "",           # пусто = «Бот Максим» (голос Кавы)
    "fish_voice_title": "",
    "fish_voices": [],             # кэш списка голосов Fish Audio
    "elevenlabs_key": "",
    "elevenlabs_voice": "21m00Tcm4TlvDq8ikWAM",
    "elevenlabs_model": "eleven_multilingual_v2",

    "piper_custom_voice": "",      # id голоса из каталога локальных голосов
}


def data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def models_dir() -> Path:
    path = data_dir() / "models"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_path() -> Path:
    return data_dir() / "robotvoice.log"


def load_config() -> dict:
    cfg = {**DEFAULTS, "fish_voices": []}
    path = data_dir() / "config.json"
    try:
        if path.exists():
            data = json.loads(path.read_text("utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except Exception:
        pass
    for key in ("input_device", "output_device", "monitor_device"):
        if not isinstance(cfg[key], dict):
            cfg[key] = None
    if not isinstance(cfg["fish_voices"], list):
        cfg["fish_voices"] = []
    for key, low, high in (("volume", 20, 150), ("realtime_silence_ms", 250, 3000),
                           ("realtime_min_ms", 150, 3000), ("realtime_max_s", 5, 30)):
        try:
            value = float(cfg[key])
            cfg[key] = int(min(high, max(low, value))) if math.isfinite(value) else DEFAULTS[key]
        except (TypeError, ValueError, OverflowError):
            cfg[key] = DEFAULTS[key]
    cfg["speech_rate"] = speech_rate(cfg["speech_rate"])
    cfg["fast_response"] = cfg["fast_response"] is True
    for key, default in DEFAULTS.items():
        if isinstance(default, str) and not isinstance(cfg[key], str):
            cfg[key] = default
    return cfg


def speech_rate(value: object) -> float:
    try:
        rate = float(value)
    except (TypeError, ValueError, OverflowError):
        return 1.0
    return min(1.5, max(0.8, rate)) if math.isfinite(rate) else 1.0


def save_config(cfg: dict) -> None:
    path = data_dir() / "config.json"
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(path)
    except Exception:
        pass


def device_ref(device) -> dict | None:
    if device is None:
        return None
    return {"name": device.name, "hostapi": device.hostapi}


def log_line(message: str) -> None:
    """Пишет строку в файл лога (без падений, если файл занят)."""
    try:
        path = log_path()
        if path.exists() and path.stat().st_size > 1_000_000:
            try:
                path.unlink()
            except Exception:
                pass
        from datetime import datetime
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except Exception:
        pass
