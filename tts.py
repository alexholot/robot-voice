# -*- coding: utf-8 -*-
"""Синтез речи: Google TTS (gTTS), офлайн мужские голоса Piper, Fish Audio и ElevenLabs."""
from __future__ import annotations

import io
import json
import re
import shutil
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit, urlunsplit

import numpy as np
import requests
import soundfile as sf
from gtts import gTTS
from piper_tts.voice import PiperVoice

from config import models_dir


class TTSError(Exception):
    pass


Notify = Callable[[str], None]

# Настоящие мужские голоса Piper: отдельные модели, а не понижение женского.
PIPER_PROVIDERS = {
    "piper_denis": ("ru_RU-denis-medium", 0.0),      # мужской ассистент, спокойный
    "piper_dmitri": ("ru_RU-dmitri-medium", 0.0),    # молодой мужской, выше
    "piper_ruslan": ("ru_RU-ruslan-medium", 0.0),    # низкий мужской
    "piper_robot": ("ru_RU-dmitri-medium", 0.32),    # молодой + металлический оттенок
}

PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

# Каталог локальных голосов Piper: скачиваются по кнопке, работают без API-ключей.
# id -> (подпись, язык, пол, размер МБ)
PIPER_CATALOG: dict[str, tuple[str, str, str, int]] = {
    "ru_RU-denis-medium": ("Денис — мужской ассистент", "ru", "m", 64),
    "ru_RU-dmitri-medium": ("Дмитрий — молодой мужской", "ru", "m", 64),
    "ru_RU-ruslan-medium": ("Руслан — низкий мужской", "ru", "m", 64),
    "ru_RU-irina-medium": ("Ирина — женский", "ru", "f", 64),
    "en_US-ryan-high": ("Ryan — мужской, US", "en", "m", 120),
    "en_US-joe-medium": ("Joe — мужской, US", "en", "m", 64),
    "en_US-hfc_male-medium": ("HFC — мужской, US", "en", "m", 64),
    "en_GB-alan-medium": ("Alan — мужской, UK", "en", "m", 64),
    "en_US-lessac-high": ("Lessac — женский, US", "en", "f", 113),
    "de_DE-thorsten-high": ("Thorsten — мужской, DE", "de", "m", 113),
    "de_DE-thorsten_emotional-medium": ("Thorsten Emotional — DE", "de", "m", 77),
    "fr_FR-tom-medium": ("Tom — мужской, FR", "fr", "m", 64),
    "fr_FR-upmc-medium": ("UPMC — мужской, FR", "fr", "m", 77),
    "es_ES-davefx-medium": ("DaveFX — мужской, ES", "es", "m", 64),
    "it_IT-riccardo-x_low": ("Riccardo — мужской, IT", "it", "m", 30),
    "pl_PL-darkman-medium": ("Darkman — мужской, PL", "pl", "m", 64),
    "uk_UA-oleksa-high": ("Олекса — мужской, UA", "uk", "m", 113),
    "uk_UA-ukrainian_tts-medium": ("Ukrainian TTS — UA", "uk", "m", 77),
    "tr_TR-dfki-medium": ("DFKI — мужской, TR", "tr", "m", 64),
}

# Голос «Бот Максим» (тот самый голос Кавы) — публичная модель Fish Audio.
FISH_API = "https://api.fish.audio/v1/tts"
FISH_MODELS_API = "https://api.fish.audio/model"
FISH_MAKSIM_VOICE = "0a438fbf645d4b84b83f763fd8617dc6"
FISH_MAKSIM_TITLE = "Бот Максим (голос Кавы)"
FISH_DEFAULT_MODEL = "s3-pro-free"   # бесплатный тариф Fish Audio
FISH_CHUNK = 450                     # бесплатный тариф режет длинные фразы — делим заранее


def normalize_fish_voice_id(value: str) -> str:
    """Принимает ID голоса или ссылку fish.audio/m/<ID> и возвращает ID."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    match = re.search(r"fish\.audio/(?:[a-z]{2}(?:-[a-z]{2})?/)?m/([A-Za-z0-9_-]+)", raw, re.I)
    if match:
        return match.group(1)
    if "://" in raw or "/" in raw:
        path = urlsplit(raw).path if "://" in raw else raw.split("?", 1)[0].split("#", 1)[0]
        raw = unquote(path).strip("/").rsplit("/", 1)[-1]
    return raw.strip()

_piper_cache: dict[str, PiperVoice] = {}
_piper_lock = threading.RLock()
CUSTOM_VOICES_FILE = "custom_voices.json"
_CUSTOM_ID_RE = re.compile(r"^custom_[a-z0-9_]+$")


def _decode_audio(data: bytes) -> tuple[np.ndarray, int]:
    try:
        audio, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=False)
    except Exception as exc:
        raise TTSError(
            "Не удалось декодировать звук от сервиса озвучки. "
            "Переустанови зависимости: install.bat."
        ) from exc
    if isinstance(audio, np.ndarray) and audio.ndim > 1:
        audio = audio.mean(axis=1)
    audio = np.asarray(audio, dtype=np.float32)
    if len(audio) == 0:
        raise TTSError("Сервис озвучки вернул пустой звук.")
    return audio, int(sr)


def robotize(audio: np.ndarray, sr: int, depth: float = 0.32, freq: float = 46.0) -> np.ndarray:
    """Лёгкая кольцевая модуляция: металлический оттенок робота, речь остаётся разборчивой."""
    x = np.asarray(audio, dtype=np.float32)
    if len(x) == 0:
        return x
    t = np.arange(len(x), dtype=np.float32) / float(sr)
    carrier = np.cos(2.0 * np.pi * freq * t).astype(np.float32)
    out = x * ((1.0 - depth) + depth * carrier)
    return np.clip(out, -1.0, 1.0).astype(np.float32)


def _piper_dir() -> Path:
    path = models_dir() / "piper"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _download(url: str, dest: Path, label: str, notify: Notify | None) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with requests.get(url, stream=True, timeout=120) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            done = 0
            next_report = 0
            with tmp.open("wb") as fh:
                for chunk in response.iter_content(1 << 20):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    if total and done >= next_report:
                        next_report = done + total // 10
                        if notify:
                            notify(f"Скачиваю {label}: {min(100, done * 100 // total)}%")
        if not done or (total and done != total):
            raise TTSError("Сервер прислал неполный файл.")
        tmp.replace(dest)
    except Exception as exc:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise TTSError(
            f"Не удалось скачать {label}. Нужен интернет только в первый раз. "
            f"Проверь соединение и попробуй ещё раз. ({exc})"
        ) from exc


def _normalize_piper_voice(voice_id: str) -> str:
    voice_id = str(voice_id or "").strip()
    if voice_id in PIPER_CATALOG:
        return voice_id
    candidate = f"ru_RU-{voice_id}-medium"
    if candidate in PIPER_CATALOG:
        return candidate
    return voice_id


def _custom_registry_path() -> Path:
    return _piper_dir() / CUSTOM_VOICES_FILE


def load_custom_voices() -> dict[str, dict]:
    """Реестр своих моделей Piper (файлы лежат рядом с голосами каталога)."""
    try:
        data = json.loads(_custom_registry_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    result: dict[str, dict] = {}
    for vid, meta in data.items():
        if isinstance(vid, str) and _CUSTOM_ID_RE.match(vid) and isinstance(meta, dict):
            result[vid] = dict(meta)
    return result


def _save_custom_voices(registry: dict[str, dict]) -> None:
    path = _custom_registry_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(registry, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def _piper_config_lang(settings: dict) -> str:
    """Язык голоса из .onnx.json (language.family или espeak.voice)."""
    language = settings.get("language")
    code = ""
    if isinstance(language, dict):
        code = language.get("family") or language.get("code") or language.get("name_english") or ""
    elif isinstance(language, str):
        code = language
    if not code:
        espeak = settings.get("espeak")
        if isinstance(espeak, dict):
            code = espeak.get("voice") or ""
    code = str(code).strip().lower().replace("_", "-").split("-")[0]
    return code if code.isalpha() and 2 <= len(code) <= 3 else "ru"


def _validate_piper_config(config_path: Path) -> tuple[dict, str]:
    try:
        if config_path.stat().st_size < 50:
            raise ValueError("файл слишком маленький")
        settings = json.loads(config_path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise TTSError(f"Не удалось прочитать настройки голоса .onnx.json: {exc}") from exc
    audio = settings.get("audio") if isinstance(settings, dict) else None
    if not isinstance(audio, dict):
        raise TTSError("Файл .onnx.json не похож на настройки голоса Piper.")
    try:
        sample_rate = int(audio.get("sample_rate") or 0)
    except (TypeError, ValueError):
        sample_rate = 0
    if sample_rate <= 0:
        raise TTSError("В настройках голоса Piper не указана частота дискретизации.")
    return settings, _piper_config_lang(settings)


def piper_voice_info(voice_id: str) -> tuple[str, str, str, int]:
    """Подпись, язык, пол и размер МБ для голоса каталога или своей модели."""
    vid = _normalize_piper_voice(voice_id)
    if vid in PIPER_CATALOG:
        return PIPER_CATALOG[vid]
    meta = load_custom_voices().get(vid)
    if meta:
        size = int(meta.get("size_mb") or 0)
        try:
            onnx, _config, _base = piper_voice_paths(vid)
            if onnx.exists():
                size = max(1, round(onnx.stat().st_size / 1_048_576))
        except (TTSError, OSError):
            pass
        return (
            str(meta.get("title") or vid),
            str(meta.get("lang") or "ru"),
            str(meta.get("gender") or "?"),
            size,
        )
    raise TTSError(f"Неизвестный локальный голос: {voice_id}")


def piper_is_custom(voice_id: str) -> bool:
    return _normalize_piper_voice(voice_id) in load_custom_voices()


def all_piper_voice_ids() -> list[str]:
    ids = list(PIPER_CATALOG)
    for vid in load_custom_voices():
        if vid not in PIPER_CATALOG:
            ids.append(vid)
    return ids


def piper_voice_paths(voice_id: str) -> tuple[Path, Path, str]:
    """Пути к .onnx/.onnx.json и папка на Hugging Face для голоса Piper."""
    vid = _normalize_piper_voice(voice_id)
    folder = _piper_dir()
    if vid in PIPER_CATALOG:
        lang_region, rest = vid.split("-", 1)
        if "-" not in rest:
            raise TTSError(f"Неизвестный локальный голос: {voice_id}")
        name, quality = rest.rsplit("-", 1)
        base = f"{PIPER_BASE}/{lang_region.split('_')[0]}/{lang_region}/{name}/{quality}/{vid}"
        return folder / f"{vid}.onnx", folder / f"{vid}.onnx.json", base
    if _CUSTOM_ID_RE.match(vid):
        return folder / f"{vid}.onnx", folder / f"{vid}.onnx.json", ""
    raise TTSError(f"Неизвестный локальный голос: {voice_id}")


def piper_downloaded(voice_id: str) -> bool:
    try:
        onnx, config, _base = piper_voice_paths(voice_id)
        vid = _normalize_piper_voice(voice_id)
        if _CUSTOM_ID_RE.match(vid) and vid not in load_custom_voices():
            return False
        if onnx.stat().st_size <= 10_000_000 or config.stat().st_size <= 1000:
            return False
        settings = json.loads(config.read_text("utf-8"))
        return isinstance(settings, dict) and bool(settings.get("audio", {}).get("sample_rate"))
    except (TTSError, OSError, ValueError, AttributeError):
        return False


def piper_downloaded_voices() -> list[str]:
    return [vid for vid in all_piper_voice_ids() if piper_downloaded(vid)]


def piper_download(voice_id: str, notify: Notify | None = None) -> Path:
    """Скачивает голос Piper из каталога. Интернет нужен только один раз."""
    with _piper_lock:
        return _piper_download(voice_id, notify)


def _piper_download(voice_id: str, notify: Notify | None) -> Path:
    vid = _normalize_piper_voice(voice_id)
    onnx, config, base = piper_voice_paths(vid)
    if vid not in PIPER_CATALOG:
        if piper_downloaded(vid):
            return onnx
        raise TTSError(
            "Своя модель голоса не найдена. Загрузи её снова в «Локальные голоса»."
        )
    if piper_downloaded(vid):
        return onnx
    title = PIPER_CATALOG[vid][0]
    if not onnx.exists() or onnx.stat().st_size < 10_000_000:
        if notify:
            notify(f"Скачиваю голос «{title}» (~{PIPER_CATALOG[vid][3]} МБ, один раз).")
        _download(f"{base}.onnx", onnx, f"голос «{title}»", notify)
    if not piper_downloaded(vid):
        _download(f"{base}.onnx.json", config, f"настройки «{title}»", notify)
    if not piper_downloaded(vid):
        raise TTSError("Скачанный голос неполный или настройки повреждены. Попробуй скачать снова.")
    with _piper_lock:
        _piper_cache.pop(vid, None)
    return onnx


def _custom_slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")[:24]
    return slug or "voice"


def piper_import_model(
    onnx_path: str | Path,
    config_path: str | Path | None = None,
    title: str | None = None,
    notify: Notify | None = None,
    source: str = "",
) -> str:
    """Добавляет свою модель Piper (.onnx + .onnx.json) в папку голосов приложения."""
    onnx_src = Path(onnx_path)
    if not onnx_src.is_file() or onnx_src.suffix.lower() != ".onnx":
        raise TTSError("Выбери файл модели Piper с расширением .onnx.")
    cfg_src = Path(config_path) if config_path else Path(str(onnx_src) + ".json")
    if not cfg_src.is_file():
        raise TTSError(
            "Рядом с .onnx нужен файл настроек .onnx.json "
            "(например, voice.onnx и voice.onnx.json)."
        )
    try:
        onnx_size = onnx_src.stat().st_size
    except OSError as exc:
        raise TTSError(f"Не удалось открыть файл модели: {exc}") from exc
    if onnx_size <= 1_000_000:
        raise TTSError("Файл .onnx слишком маленький — это не похоже на модель голоса Piper.")
    settings, lang = _validate_piper_config(cfg_src)
    if not title:
        dataset = settings.get("dataset")
        title = dataset if isinstance(dataset, str) and dataset.strip() else onnx_src.stem
    title = " ".join(str(title).split())[:60] or "Своя модель"
    vid = f"custom_{_custom_slug(title)}_{uuid.uuid4().hex[:6]}"
    dest_onnx, dest_cfg, _base = piper_voice_paths(vid)
    if notify:
        notify(f"Загружаю модель «{title}»…")
    try:
        shutil.copy2(onnx_src, dest_onnx)
        shutil.copy2(cfg_src, dest_cfg)
    except OSError as exc:
        for path in (dest_onnx, dest_cfg):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise TTSError(f"Не удалось скопировать модель голоса: {exc}") from exc

    with _piper_lock:
        try:
            voice = PiperVoice.load(str(dest_onnx))
        except Exception as exc:  # noqa: BLE001
            for path in (dest_onnx, dest_cfg):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise TTSError(f"Piper не смог загрузить модель «{title}»: {exc}") from exc
        registry = load_custom_voices()
        registry[vid] = {
            "title": title,
            "lang": lang,
            "gender": "?",
            "size_mb": max(1, round(onnx_size / 1_048_576)),
            "source": str(source or ""),
        }
        try:
            _save_custom_voices(registry)
        except OSError as exc:
            _piper_cache.pop(vid, None)
            for path in (dest_onnx, dest_cfg):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise TTSError(f"Не удалось сохранить список своих моделей: {exc}") from exc
        _piper_cache[vid] = voice
    return vid


def _require_http_url(url: str, label: str) -> str:
    url = str(url or "").strip()
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise TTSError(f"Некорректная ссылка на {label}: нужен адрес http:// или https://")
    return url


def _piper_url_pair(model_url: str, config_url: str | None = None) -> tuple[str, str]:
    """Возвращает ссылки на .onnx и .onnx.json (вторую выводит из первой)."""
    model_url = _require_http_url(model_url, "модель")
    parts = urlsplit(model_url)
    path = parts.path
    if path.lower().endswith(".onnx.json"):
        config_url = config_url or model_url
        path = path[:-5]
        model_url = urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))
    if not path.lower().endswith(".onnx"):
        raise TTSError("Ссылка должна вести на файл модели .onnx (например, …/voice.onnx).")
    if config_url:
        config_url = _require_http_url(config_url, "настройки")
    else:
        config_url = urlunsplit((parts.scheme, parts.netloc, path + ".json", parts.query, ""))
    return model_url, config_url


def validate_piper_urls(model_url: str, config_url: str | None = None) -> tuple[str, str]:
    """Проверяет ссылки до скачивания и возвращает пару (.onnx, .onnx.json)."""
    return _piper_url_pair(model_url, config_url)


def piper_download_url(
    model_url: str,
    config_url: str | None = None,
    title: str | None = None,
    notify: Notify | None = None,
) -> str:
    """Скачивает модель Piper по прямой ссылке и добавляет её в приложение."""
    model_url, config_url = _piper_url_pair(model_url, config_url)
    stem = Path(unquote(urlsplit(model_url).path)).name
    if stem.lower().endswith(".onnx"):
        stem = stem[:-5]
    title = (title or "").strip() or stem or "Голос из интернета"
    temp_dir = Path(tempfile.mkdtemp(prefix=".import-", dir=str(_piper_dir())))
    try:
        onnx_tmp = temp_dir / "model.onnx"
        cfg_tmp = temp_dir / "model.onnx.json"
        if notify:
            notify(f"Скачиваю модель «{title}»…")
        _download(model_url, onnx_tmp, f"модель «{title}»", notify)
        if notify:
            notify(f"Скачиваю настройки «{title}»…")
        _download(config_url, cfg_tmp, f"настройки «{title}»", notify)
        return piper_import_model(onnx_tmp, cfg_tmp, title=title, notify=notify, source=model_url)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def piper_delete(voice_id: str) -> None:
    vid = _normalize_piper_voice(voice_id)
    try:
        onnx, config, _base = piper_voice_paths(vid)
    except TTSError:
        return
    with _piper_lock:
        _piper_cache.pop(vid, None)
        if vid in load_custom_voices():
            registry = load_custom_voices()
            registry.pop(vid, None)
            try:
                _save_custom_voices(registry)
            except OSError as exc:
                raise TTSError(f"Не удалось удалить запись о голосе: {exc}") from exc
        for path in (onnx, config):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                raise TTSError(f"Не удалось удалить голос: {exc}") from exc


def _ensure_piper_model(model: str, notify: Notify | None) -> Path:
    return piper_download(model, notify)


def _get_piper_voice(model: str, notify: Notify | None) -> PiperVoice:
    vid = _normalize_piper_voice(model)
    with _piper_lock:
        cached = _piper_cache.get(vid)
        if cached is not None:
            return cached
        path = _ensure_piper_model(model, notify)
        try:
            voice = PiperVoice.load(str(path))
        except Exception as exc:
            raise TTSError(
                "Не удалось загрузить офлайн-голос. Удали папку "
                f"«{_piper_dir()}» и попробуй снова. ({exc})"
            ) from exc
        _piper_cache[vid] = voice
        return voice


def piper_synth(text: str, model: str, notify: Notify | None = None) -> tuple[np.ndarray, int]:
    """Озвучивает текст локальным голосом Piper. Работает без интернета после загрузки модели."""
    voice = _get_piper_voice(model, notify)
    parts: list[np.ndarray] = []
    sr = 22050
    try:
        for chunk in voice.synthesize(text):
            parts.append(np.asarray(chunk.audio_float_array, dtype=np.float32))
            sr = int(chunk.sample_rate)
    except Exception as exc:
        raise TTSError(f"Офлайн-голос не смог озвучить фразу: {exc}") from exc
    if not parts:
        raise TTSError("Офлайн-голос вернул пустой звук.")
    audio = np.concatenate(parts)
    peak = float(np.max(np.abs(audio)))
    if peak > 1e-4:
        audio = audio * (0.9 / peak)
    return audio.astype(np.float32), sr


def google_tts(text: str, lang: str = "ru", tld: str = "ru", slow: bool = False) -> tuple[np.ndarray, int]:
    buffer = io.BytesIO()
    try:
        gTTS(text=text, lang=lang, tld=tld, slow=slow, timeout=(10, 30)).write_to_fp(buffer)
    except Exception as exc:
        message = str(exc)
        hint = ""
        if "429" in message or "Too Many Requests" in message:
            hint = " Google временно ограничил запросы — подожди минуту."
        elif "Failed to connect" in message or "Connection" in message or "timed out" in message.lower():
            hint = " Проверь интернет: голос Google работает онлайн."
        raise TTSError(f"Google TTS не смог озвучить фразу: {message}.{hint}") from exc
    return _decode_audio(buffer.getvalue())


def elevenlabs_tts(text: str, api_key: str, voice_id: str, model_id: str) -> tuple[np.ndarray, int]:
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    headers = {
        "xi-api-key": api_key,
        "Accept": "audio/mpeg",
        "Content-Type": "application/json",
    }
    payload = {
        "text": text,
        "model_id": model_id or "eleven_multilingual_v2",
        "voice_settings": {
            "stability": 0.45,
            "similarity_boost": 0.8,
            "style": 0.0,
            "use_speaker_boost": True,
        },
    }
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=45)
    except Exception as exc:
        raise TTSError(f"ElevenLabs недоступен: {exc}") from exc
    if response.status_code != 200:
        detail = ""
        try:
            data = response.json()
            detail = data.get("detail", {}).get("message") or data.get("detail") or ""
        except Exception:
            detail = response.text[:200]
        if response.status_code == 401:
            raise TTSError("ElevenLabs: неверный API-ключ. Проверь ключ в настройках.")
        if response.status_code in (402, 429):
            raise TTSError("ElevenLabs: закончилась квота или слишком много запросов.")
        raise TTSError(f"ElevenLabs вернул ошибку {response.status_code}: {detail}")
    return _decode_audio(response.content)


def _split_for_fish(text: str, limit: int = FISH_CHUNK) -> list[str]:
    """Делит длинную фразу по границам предложений, чтобы уложиться в лимит бесплатного тарифа."""
    text = " ".join(text.split())
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = -1
        for sep in (". ", "! ", "? ", "; ", ", "):
            pos = rest.rfind(sep, 0, limit)
            if pos > limit // 3:
                cut = pos + len(sep) - 1
                break
        if cut <= 0:
            cut = rest.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        parts.append(rest)
    return [part for part in parts if part]


def fish_tts(text: str, api_key: str, model: str = FISH_DEFAULT_MODEL,
              voice_id: str = FISH_MAKSIM_VOICE,
              notify: Notify | None = None, *, fast: bool = False,
              cancel: threading.Event | None = None) -> tuple[np.ndarray, int]:
    """Озвучивает текст выбранным голосом Fish Audio."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "model": (model or FISH_DEFAULT_MODEL).strip() or FISH_DEFAULT_MODEL,
    }
    reference = (voice_id or "").strip() or FISH_MAKSIM_VOICE
    chunks = _split_for_fish(text)
    pieces: list[np.ndarray] = []
    sr = 44100
    for index, chunk in enumerate(chunks):
        if cancel is not None and cancel.is_set():
            raise TTSError("Озвучка отменена.")
        payload = {
            "text": chunk,
            "reference_id": reference,
            "format": "wav",
            "sample_rate": 44100,
            "chunk_length": 100 if fast else 300,
            "normalize": True,
            "latency": "low" if fast else "normal",
            "prosody": {"speed": 1.0, "volume": 0, "normalize_loudness": True},
        }
        try:
            response = requests.post(FISH_API, headers=headers, json=payload, timeout=90)
        except Exception as exc:
            raise TTSError(f"Fish Audio недоступен: {exc}") from exc
        if response.status_code != 200:
            detail = ""
            try:
                data = response.json()
                detail = str(data.get("message") or data.get("detail") or "")
            except Exception:
                detail = response.text[:200]
            if response.status_code == 401:
                raise TTSError(
                    "Fish Audio: неверный API-ключ. Открой «Настроить Fish Audio» и вставь ключ заново."
                )
            if response.status_code == 402:
                raise TTSError(
                    "Fish Audio: закончился лимит или нужен баланс. "
                    "Проверь ключ и тариф на fish.audio (модель s3-pro-free — бесплатная)."
                )
            if response.status_code == 403:
                raise TTSError("Fish Audio: ключу запрещён доступ к озвучке (scope tts:write).")
            if response.status_code == 429:
                raise TTSError("Fish Audio: слишком много запросов — подожди минуту.")
            if response.status_code == 503:
                raise TTSError("Fish Audio перегружен — попробуй ещё раз через несколько секунд.")
            raise TTSError(f"Fish Audio вернул ошибку {response.status_code}: {detail}")
        piece, sr = _decode_audio(response.content)
        pieces.append(piece)
        if notify and len(chunks) > 1 and index + 1 < len(chunks):
            notify(f"Бот Максим: синтезирую часть {index + 2} из {len(chunks)}…")

    if len(pieces) > 1:
        gap = np.zeros(int(sr * 0.12), dtype=np.float32)
        merged: list[np.ndarray] = []
        for i, piece in enumerate(pieces):
            if i:
                merged.append(gap)
            merged.append(piece)
        audio = np.concatenate(merged)
    else:
        audio = pieces[0]

    peak = float(np.max(np.abs(audio)))
    if peak > 1e-4:
        audio = audio * (0.9 / peak)
    return audio.astype(np.float32), sr


def fish_list_voices(api_key: str) -> list[dict]:
    """Список голосов Fish Audio: свои модели + популярные публичные."""
    headers = {"Authorization": f"Bearer {api_key}"}
    voices: list[dict] = []
    seen: set[str] = set()

    def fetch(params: dict) -> list[dict]:
        try:
            response = requests.get(FISH_MODELS_API, headers=headers, params=params, timeout=30)
        except Exception as exc:
            raise TTSError(f"Fish Audio недоступен: {exc}") from exc
        if response.status_code == 401:
            raise TTSError(
                "Fish Audio: неверный API-ключ. Проверь ключ на fish.audio/app/api-keys."
            )
        if response.status_code != 200:
            raise TTSError(f"Fish Audio вернул ошибку {response.status_code} при загрузке голосов.")
        try:
            data = response.json()
        except Exception as exc:
            raise TTSError("Fish Audio прислал непонятный ответ со списком голосов.") from exc
        return list(data.get("items") or [])

    own_failed = False
    try:
        batches = [fetch({"page_size": 100, "page_number": 1, "self": "true"})]
    except TTSError:
        own_failed = True
        batches = []
    try:
        batches.append(fetch({"page_size": 100, "page_number": 1, "sort_by": "score", "language": "ru"}))
    except TTSError:
        if not batches:
            raise

    for items in batches:
        for item in items:
            voice_id = str(item.get("_id") or "").strip()
            if not voice_id or voice_id == FISH_MAKSIM_VOICE or voice_id in seen:
                continue
            if item.get("type") not in (None, "tts"):
                continue
            if item.get("state") not in (None, "trained"):
                continue
            seen.add(voice_id)
            voices.append(
                {
                    "id": voice_id,
                    "title": str(item.get("title") or "Без названия").strip() or "Без названия",
                }
            )
    if own_failed and not voices:
        raise TTSError("Не удалось получить список голосов Fish Audio.")
    return voices


class TextToSpeech:
    def synth(self, text: str, cfg: dict, notify: Notify | None = None) -> tuple[np.ndarray, int]:
        cancel = cfg.get("_cancel")
        if cancel is not None and cancel.is_set():
            raise TTSError("Озвучка отменена.")
        text = " ".join(str(text).split()).strip()
        if not text:
            raise TTSError("Пустая фраза.")
        if len(text) > 1500:
            text = text[:1500].rsplit(" ", 1)[0] + "…"

        provider = str(cfg.get("tts_provider", "google"))
        if provider == "elevenlabs":
            key = str(cfg.get("elevenlabs_key", "")).strip()
            if not key:
                raise TTSError(
                    "Для ElevenLabs нужен API-ключ: «Настроить ElevenLabs» → вставь ключ. "
                    "Либо выбери мужской голос."
                )
            return elevenlabs_tts(
                text,
                key,
                str(cfg.get("elevenlabs_voice", "21m00Tcm4TlvDq8ikWAM")),
                str(cfg.get("elevenlabs_model", "eleven_multilingual_v2")),
            )

        if provider in ("fish_maksim", "fish_voice"):
            key = str(cfg.get("fish_api_key", "")).strip()
            if not key:
                raise TTSError(
                    "Для голосов Fish Audio нужен бесплатный API-ключ: "
                    "нажми «Настроить Fish Audio» и вставь ключ."
                )
            voice_id = FISH_MAKSIM_VOICE
            if provider == "fish_voice":
                voice_id = str(cfg.get("fish_voice_id", "")).strip() or FISH_MAKSIM_VOICE
            return fish_tts(
                text,
                key,
                str(cfg.get("fish_model", FISH_DEFAULT_MODEL)),
                voice_id,
                notify,
                fast=bool(cfg.get("fast_response", False)),
                cancel=cfg.get("_cancel"),
            )

        if provider == "piper_custom":
            voice_id = str(cfg.get("piper_custom_voice", "")).strip()
            if not voice_id or not piper_downloaded(voice_id):
                raise TTSError(
                    "Локальный голос не скачан. Открой «Локальные голоса» и загрузи его "
                    "(интернет нужен только один раз)."
                )
            voice_lang = piper_voice_info(voice_id)[1]
            lang = str(cfg.get("tts_lang", "ru"))
            if lang != voice_lang:
                raise TTSError(f"Этот локальный голос говорит по-{voice_lang}. Выбери подходящий язык озвучки.")
            else:
                return piper_synth(text, voice_id, notify)

        piper_config = PIPER_PROVIDERS.get(provider)
        if piper_config is not None:
            lang = str(cfg.get("tts_lang", "ru"))
            if lang != "ru":
                if notify:
                    notify("Мужские голоса пока только русские — для другого языка озвучки использую Google.")
            else:
                model, robot_depth = piper_config
                audio, sr = piper_synth(text, model, notify)
                if robot_depth > 0:
                    audio = robotize(audio, sr, depth=robot_depth)
                return audio, sr

        return google_tts(
            text,
            lang=str(cfg.get("tts_lang", "ru")),
            tld=str(cfg.get("tts_tld", "ru")),
            slow=bool(cfg.get("tts_slow", False)),
        )
