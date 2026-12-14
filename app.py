# -*- coding: utf-8 -*-
"""Голосовой робот: микрофон → текст → голос → виртуальный кабель."""
from __future__ import annotations

import io
import queue
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

import numpy as np
import soundfile as sf
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import audio_engine as ae
from audio_engine import Device, Player, Recorder, make_tone, play_once
from config import data_dir, load_config, log_line, save_config, speech_rate
from hotkey import HOTKEYS, HotkeyWatcher
from realtime import RealtimeListener
from stt import STTError, SpeechToText
from studio_ui import (
    BG, CARD, CARD2, BORDER, FG, MUTED, ACCENT, ACCENT2, GREEN, ORANGE, RED, INK,
    Stage, Waveform, audio_envelope, blend, system_motion_enabled,
)
from tts import (
    FISH_MAKSIM_TITLE,
    FISH_MAKSIM_VOICE,
    TTSError,
    TextToSpeech,
    all_piper_voice_ids,
    fish_list_voices,
    normalize_fish_voice_id,
    piper_delete,
    piper_download,
    piper_download_url,
    piper_downloaded,
    piper_downloaded_voices,
    piper_import_model,
    piper_is_custom,
    piper_voice_info,
    validate_piper_urls,
)

# ---------- оформление ----------
FONT = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 9)
FONT_BOLD = ("Segoe UI", 10, "bold")
FONT_MONO = ("Consolas", 9)

STT_LANGS = [
    ("ru-RU", "Русский"),
    ("en-US", "English (US)"),
    ("en-GB", "English (UK)"),
    ("uk-UA", "Українська"),
    ("de-DE", "Deutsch"),
    ("fr-FR", "Français"),
    ("es-ES", "Español"),
    ("it-IT", "Italiano"),
    ("pt-BR", "Português (BR)"),
    ("tr-TR", "Türkçe"),
    ("pl-PL", "Polski"),
    ("ja-JP", "日本語"),
    ("ko-KR", "한국어"),
    ("zh-CN", "中文"),
]

# (lang, tld, подпись)
VOICE_PRESETS = [
    ("ru", "ru", "Русский — Россия"),
    ("ru", "com", "Русский — с акцентом US"),
    ("en", "com", "English — US"),
    ("en", "co.uk", "English — UK"),
    ("en", "com.au", "English — Australia"),
    ("uk", "com", "Українська"),
    ("de", "de", "Deutsch"),
    ("fr", "fr", "Français"),
    ("es", "es", "Español"),
    ("it", "it", "Italiano"),
    ("pt", "com.br", "Português — BR"),
    ("tr", "com.tr", "Türkçe"),
    ("pl", "pl", "Polski"),
    ("ja", "co.jp", "日本語"),
    ("ko", "co.kr", "한국어"),
    ("zh-CN", "com", "中文"),
]

# варианты в поле «Голос»: подпись -> значение tts_provider
TTS_CHOICES = {
    "Google (женский)": "google",
    "Мужской ассистент": "piper_denis",
    "Мужской молодой": "piper_dmitri",
    "Мужской низкий": "piper_ruslan",
    "Мужской робот": "piper_robot",
    "Бот Максим": "fish_maksim",
    "ElevenLabs": "elevenlabs",
}

# варианты в поле «Распознавание»: подпись -> (движок, модель Whisper)
STT_ENGINE_CHOICES = {
    "GigaAM v4 (локально, пунктуация)": ("gigaam", "v4-e2e-rnnt"),
    "GigaAM v3 (локально, пунктуация)": ("gigaam", "v3-e2e-rnnt"),
    "Whisper small (локально)": ("whisper", "small"),
    "Whisper medium (локально, точнее)": ("whisper", "medium"),
    "Whisper large-turbo (максимум, медленно)": ("whisper", "large-v3-turbo"),
    "Google (онлайн)": ("google", None),
    "Vosk (офлайн)": ("vosk", None),
}
TTS_CHOICE_BY_PROVIDER = {provider: label for label, provider in TTS_CHOICES.items()}

MODE_LABELS = {
    "hold": "Удерживать клавишу",
    "toggle": "Нажать — говорить",
    "realtime": "Непрерывно (real-time)",
}
MODE_BY_LABEL = {label: value for value, label in MODE_LABELS.items()}

# эти голоса уже есть в основном списке «Голос» — не дублируем их как локальные
FIXED_PIPER_VOICES = {"ru_RU-denis-medium", "ru_RU-dmitri-medium", "ru_RU-ruslan-medium"}
# старые настройки «пониженного женского» голоса -> настоящий мужской голос
LEGACY_VOICE_PROVIDER = {"male": "piper_robot", "male_low": "piper_ruslan"}
# промежуточные онлайн-голоса -> офлайн-голоса Piper
LEGACY_PROVIDER = {
    "edge_male": "piper_denis",
    "edge_young": "piper_dmitri",
    "edge_robot": "piper_robot",
}

TEST_PHRASES = {
    "ru": "Привет! Это проверка голосового робота. Раз, два, три.",
    "en": "Hello! This is a robot voice test. One, two, three.",
    "uk": "Привіт! Це перевірка голосового робота. Раз, два, три.",
    "de": "Hallo! Dies ist ein Test der Roboterstimme. Eins, zwei, drei.",
    "fr": "Bonjour ! Ceci est un test de la voix robotique. Un, deux, trois.",
    "es": "¡Hola! Esta es una prueba de la voz del robot. Uno, dos, tres.",
    "it": "Ciao! Questo è un test della voce robotica. Uno, due, tre.",
    "pt": "Olá! Este é um teste da voz do robô. Um, dois, três.",
    "tr": "Merhaba! Bu bir robot ses testi. Bir, iki, üç.",
    "pl": "Cześć! To test głosu robota. Raz, dwa, trzy.",
    "ja": "こんにちは！これはロボットの声のテストです。いち、に、さん。",
    "ko": "안녕하세요! 로봇 음성 테스트입니다. 하나, 둘, 셋.",
    "zh-CN": "你好！这是机器人语音测试。一、二、三。",
}

CABLE_SITE = "https://vb-audio.com/Cable/"
CABLE_ZIP = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack43.zip"


def _voice_display(lang: str, tld: str) -> str:
    for code, region, label in VOICE_PRESETS:
        if code == lang and region == tld:
            return label
    return f"{lang} / {tld}"


class RobotVoiceApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self._closing = False
        self._loading = True
        self._job = 0
        self._cancel = threading.Event()
        self._save_after_id = None
        self._last_audio: tuple[np.ndarray, int] | None = None
        self._cable_mic: str | None = None
        self._cable_title: str | None = None
        self._realtime: RealtimeListener | None = None
        self._realtime_busy = False
        self._listen_pauses: dict[int, RealtimeListener] = {}
        self._listen_lock = threading.RLock()
        self._orb_state = "ready"
        self._motion = system_motion_enabled()
        self._job_error = False
        self._realtime_suspended = False
        self._previewing = False
        self._voice_tiles = []
        self._responsive_calls = []
        self._page_animation = None
        self._text_win: tk.Toplevel | None = None
        self._text_input: tk.Text | None = None
        self._text_status_label: tk.Label | None = None
        self._text_job: int | None = None

        self.cfg = load_config()
        self.q: queue.Queue = queue.Queue()
        self.fish_voices: list[dict] = [
            voice for voice in (self.cfg.get("fish_voices") or [])
            if isinstance(voice, dict) and voice.get("id")
        ]
        self.fish_label_map: dict[str, dict] = {}
        self.local_label_map: dict[str, str] = {}

        self.devices = ae.list_devices()
        self.input_dev = ae.find_device(self.devices, self.cfg.get("input_device"), "input") or ae.preferred_input(self.devices)
        self.output_dev = ae.find_device(self.devices, self.cfg.get("output_device"), "output")
        if self.output_dev is None:
            cable = ae.preferred_cable(self.devices)
            self.output_dev = cable[0] if cable else ae.preferred_monitor(self.devices)
        self.monitor_dev = ae.find_device(self.devices, self.cfg.get("monitor_device"), "output")
        if self.monitor_dev is None:
            self.monitor_dev = ae.preferred_monitor(self.devices)
        if self.monitor_dev is not None and self.output_dev is not None and self.monitor_dev.index == self.output_dev.index:
            self.monitor_dev = None

        self.player = Player()
        self.stt = SpeechToText(
            log=lambda level, msg: self.q.put(("log", level, msg)),
            progress=lambda _p: None,
        )
        self.tts = TextToSpeech()
        self.recorder = Recorder(max_seconds=30.0, on_limit=lambda: self.q.put(("auto_stop",)))

        self._configure_window()
        self._build_styles()
        self._build_ui()
        self._loading = False

        self._open_initial_mic()
        self._start_hotkey()
        self._apply_realtime()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Escape>", lambda _e: self._stop_everything())
        self._pump_call = self.root.after(40, self._pump)
        self._tick_call = self.root.after(70, self._tick)

        self._welcome()
        self._warm_stt()

    # ---------- окно ----------
    def _configure_window(self) -> None:
        self.root.title("Robot Voice — робот говорит за тебя")
        self.root.configure(bg=BG)
        self.root.minsize(360, 560)
        width, height = 1120, 850
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        width = min(width, screen_w - 30)
        height = min(height, screen_h - 80)
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - 20)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _build_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(".", background=CARD, foreground=FG, font=FONT)
        style.configure("TCombobox", fieldbackground=CARD2, background=CARD2, foreground=FG,
                        arrowcolor=MUTED, borderwidth=1, padding=9, bordercolor=BORDER,
                        lightcolor=BORDER, darkcolor=BORDER)
        style.map("TCombobox",
                  fieldbackground=[("readonly", CARD2)],
                  foreground=[("readonly", FG)],
                  selectbackground=[("readonly", CARD2)],
                  selectforeground=[("readonly", FG)])
        self.root.option_add("*TCombobox*Listbox.background", CARD2)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", INK)
        self.root.option_add("*TCombobox*Listbox.font", FONT)

        # поля ввода: тёмный фон и светлый текст (иначе в тёмной теме текст белый на белом)
        style.configure("TEntry", fieldbackground=CARD2, foreground=FG, insertcolor=FG,
                        bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                        borderwidth=1, relief="flat", padding=5)
        style.map("TEntry",
                  fieldbackground=[("disabled", "#151a22")],
                  foreground=[("disabled", MUTED)],
                  insertcolor=[("disabled", MUTED)],
                  bordercolor=[("focus", ACCENT)],
                  lightcolor=[("focus", ACCENT)],
                  darkcolor=[("focus", ACCENT)],
                  selectbackground=[("!disabled", ACCENT)],
                  selectforeground=[("!disabled", INK)])

        style.configure("TButton", background=CARD2, foreground=FG, borderwidth=0,
                        relief="flat", padding=(15, 11), font=FONT,
                        bordercolor=CARD2, lightcolor=CARD2, darkcolor=CARD2)
        style.map("TButton", background=[("active", "#2a3346"), ("disabled", "#1a1f28")],
                  foreground=[("disabled", "#5c6678")],
                  bordercolor=[("active", CARD2), ("disabled", CARD2)],
                  lightcolor=[("active", CARD2), ("disabled", CARD2)],
                  darkcolor=[("active", CARD2), ("disabled", CARD2)])
        style.configure("Accent.TButton", background=ACCENT, foreground=INK,
                        borderwidth=0, relief="flat", padding=(16, 9), font=FONT_BOLD,
                        bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT)
        style.map("Accent.TButton", background=[("active", "#cbbaff"), ("disabled", CARD2)],
                  foreground=[("disabled", MUTED)],
                  bordercolor=[("active", "#6f9bff"), ("disabled", "#2b3550")],
                  lightcolor=[("active", "#6f9bff"), ("disabled", "#2b3550")],
                  darkcolor=[("active", "#6f9bff"), ("disabled", "#2b3550")])
        style.configure("Record.TButton", background=ACCENT, foreground=INK,
                        padding=(20, 13), font=("Segoe UI", 12, "bold"), borderwidth=0)
        style.map("Record.TButton", background=[("active", "#d0beff"), ("pressed", "#a58ae8")])
        style.configure("Stop.TButton", background="#ffadb7", foreground=INK,
                        padding=(20, 13), font=("Segoe UI", 12, "bold"), borderwidth=0)
        style.map("Stop.TButton", background=[("active", "#ffc4ca")])
        style.configure("Nav.TButton", padding=(12, 11), background=BG, foreground=MUTED)
        style.map("Nav.TButton", background=[("active", CARD2)], foreground=[("active", FG)])
        style.configure("Selected.Nav.TButton", background=CARD2, foreground=FG)
        style.configure("TCheckbutton", background=CARD, foreground=FG, font=FONT,
                        indicatorbackground=CARD2, indicatorforeground=ACCENT,
                        upperbordercolor=BORDER, lowerbordercolor=BORDER)
        style.map("TCheckbutton", background=[("active", CARD)], foreground=[("active", FG)],
                  indicatorbackground=[("selected", ACCENT), ("active", CARD2)],
                  indicatorforeground=[("selected", "#ffffff")])
        style.configure("VU.Horizontal.TProgressbar", troughcolor="#0b0e14", background=GREEN,
                        borderwidth=0, thickness=8)
        for scale_name in ("TScale", "Horizontal.TScale"):
            style.configure(scale_name, background=CARD, troughcolor="#0b0e14",
                            bordercolor="#0b0e14", lightcolor=ACCENT, darkcolor="#0b0e14",
                            sliderrelief="flat", sliderlength=16)
        style.map("Horizontal.TScale", background=[("active", ACCENT)])
        style.configure("TScrollbar", background=CARD2, troughcolor=CARD, bordercolor=CARD,
                        arrowcolor=MUTED, borderwidth=0, relief="flat", width=10,
                        lightcolor=CARD2, darkcolor=CARD2)
        style.map("TScrollbar", background=[("active", "#334055"), ("pressed", ACCENT)],
                  arrowcolor=[("active", FG)])
        style.configure("Local.Treeview", background=CARD2, fieldbackground=CARD2,
                        foreground=FG, borderwidth=0, rowheight=27, font=FONT,
                        bordercolor=CARD2, lightcolor=CARD2, darkcolor=CARD2)
        style.map("Local.Treeview",
                  background=[("selected", ACCENT)],
                  foreground=[("selected", INK)])
        style.configure("Local.Treeview.Heading", background=CARD, foreground=MUTED,
                        borderwidth=0, font=FONT_BOLD, padding=(8, 6))
        style.map("Local.Treeview.Heading", background=[("active", CARD2)])

    # ---------- UI ----------
    def _card(self, parent: tk.Widget, title: str, row: int, expand: bool = False,
              accent: str = ACCENT) -> tk.Frame:
        outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        outer.grid(row=row, column=0, sticky="nsew" if expand else "ew", pady=(0, 12))
        tk.Frame(outer, bg=accent, width=3).pack(side="left", fill="y")
        inner = tk.Frame(outer, bg=CARD)
        inner.pack(side="left", fill="both", expand=True)
        head = tk.Frame(inner, bg=CARD)
        head.pack(fill="x", padx=16, pady=(11, 0))
        tk.Label(head, text=title, bg=CARD, fg=accent, font=("Segoe UI", 9, "bold")).pack(side="left")
        body = tk.Frame(inner, bg=CARD)
        body.pack(fill="both", expand=True, padx=16, pady=(9, 14))
        return body

    def _label(self, parent: tk.Widget, text: str, muted: bool = False) -> tk.Label:
        return tk.Label(parent, text=text, bg=CARD, fg=MUTED if muted else FG,
                        font=FONT_SMALL if muted else FONT, anchor="w")

    def _combo(self, parent: tk.Widget, values: list[str], width: int = 34) -> ttk.Combobox:
        combo = ttk.Combobox(parent, values=values, state="readonly", width=width, font=FONT)
        combo.configure(height=min(18, max(6, len(values))))
        return combo

    def _build_ui(self) -> None:
        shell = tk.Frame(self.root, bg=BG)
        shell.pack(fill="both", expand=True, padx=16, pady=12)
        header = tk.Frame(shell, bg=BG)
        header.pack(fill="x", pady=(0, 12))
        tk.Label(header, text="◕", bg=BG, fg=ACCENT, font=("Segoe UI", 25, "bold")).pack(side="left")
        self._brand = tk.Label(header, text="robot voice", bg=BG, fg=FG, font=("Segoe UI", 21, "bold"))
        self._brand.pack(side="left", padx=10)
        self.status_label = tk.Label(header, text="●  ГОТОВ", bg=CARD2, fg=GREEN,
                                     font=("Segoe UI", 9, "bold"), padx=12, pady=9)
        self.status_label.pack(side="right")
        nav = tk.Frame(shell, bg=BG)
        nav.pack(fill="x", pady=(0, 14))
        self._nav_buttons = {}
        for name, title in (("studio", "Студия"), ("voices", "Голоса"), ("settings", "Настройки")):
            button = ttk.Button(nav, text=title, style="Nav.TButton", command=lambda key=name: self._show_page(key))
            button.pack(side="left", padx=(0, 4))
            self._nav_buttons[name] = button
        self._viewport = tk.Canvas(shell, bg=BG, highlightthickness=0, width=1)
        scrollbar = ttk.Scrollbar(shell, orient="vertical", command=self._viewport.yview)
        scrollbar.pack(side="right", fill="y")
        self._viewport.pack(side="left", fill="both", expand=True)
        self._viewport.configure(yscrollcommand=scrollbar.set)
        self._page_host = tk.Frame(self._viewport, bg=BG)
        self._page_window = self._viewport.create_window(0, 0, window=self._page_host, anchor="nw")
        self._pages = {name: tk.Frame(self._page_host, bg=BG) for name in self._nav_buttons}
        self._viewport.bind("<Configure>", self._resize_studio)
        self._page_host.bind("<Configure>", lambda _e: self._viewport.configure(scrollregion=self._viewport.bbox("all")))
        self.root.bind_all("<MouseWheel>", self._scroll_studio, add="+")
        self.root.bind("<FocusIn>", self._scroll_focused_control, add="+")
        self._current_page = "studio"
        self._pages["studio"].pack(fill="x")
        self.stage = Stage(self._pages["studio"], self._record_click, motion=self._motion)
        self.stage.pack(fill="x", pady=(0, 16))
        self._studio_actions = tk.Frame(self._pages["studio"], bg=BG)
        self._studio_actions.columnconfigure((0, 1), weight=1, uniform="studio-actions")
        ttk.Button(self._studio_actions, text="Написать текст", command=self._show_text_input).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ttk.Button(self._studio_actions, text="К результату ↓", command=self._jump_to_result).grid(row=0, column=1, sticky="ew", padx=(4, 0))
        studio_row = tk.Frame(self._pages["studio"], bg=BG)
        studio_row.pack(fill="x")
        self._studio_row = studio_row
        self._voice_panel = tk.Frame(studio_row, bg=CARD, padx=22, pady=16)
        self._result_panel = tk.Frame(studio_row, bg=CARD, padx=22, pady=16)
        tk.Label(self._voice_panel, text="Твой голос", bg=CARD, fg=FG,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w")
        tk.Label(self._voice_panel, text="Выбери, как будешь звучать", bg=CARD, fg=MUTED, font=FONT).pack(anchor="w", pady=(4, 10))
        self._quick_voices = tk.Frame(self._voice_panel, bg=CARD)
        self._quick_voices.pack(fill="x")
        for index, (label, title, detail, symbol, color) in enumerate((
            ("Бот Максим", "Бот Максим", "Fish Audio · онлайн", "✦", ACCENT),
            ("Мужской робот", "Робот", "Piper · офлайн", "▥", GREEN),
            ("Мужской низкий", "Глубокий", "Piper · офлайн", "≋", "#ffb8cb"),
            ("Google (женский)", "Google", "Онлайн · без ключа", "◉", "#ffd08c"),
        )):
            tile = tk.Button(self._quick_voices, text=f"{symbol}  {title}\n{detail}",
                             command=lambda value=label: self._select_voice(value),
                             bg=CARD2, fg=FG, activebackground=BORDER, activeforeground=FG,
                             relief="flat", bd=0, highlightthickness=1, highlightbackground=BORDER,
                             highlightcolor=color, anchor="w", padx=12, pady=9,
                             font=("Segoe UI", 10), cursor="hand2", takefocus=True)
            tile.grid(row=index // 2, column=index % 2, sticky="ew", padx=(0, 8), pady=(0, 8))
            self._voice_tiles.append((tile, label, color))
        for column in (0, 1):
            self._quick_voices.grid_columnconfigure(column, weight=1, uniform="tiles")
        self._label(self._voice_panel, "Все голоса").pack(anchor="w", pady=(4, 5))
        self.provider_var = tk.StringVar()
        self.provider_combo = self._combo(self._voice_panel, self._provider_labels(), 12)
        self.provider_combo.pack(fill="x")
        self.provider_combo.bind("<<ComboboxSelected>>", self._on_provider_changed)
        self.help_key = ttk.Button(self._voice_panel, text="Настроить голос", command=self._show_fish_dialog)
        self.help_key.pack(fill="x", pady=(8, 0))
        self._voice_setup = tk.Label(self._voice_panel, bg=CARD, fg=ORANGE, font=FONT_SMALL,
                                     justify="left", anchor="w")
        ttk.Button(self._voice_panel, text="Библиотека и свои модели →", command=lambda: self._show_page("voices")).pack(fill="x", pady=(8, 0))

        tk.Label(self._result_panel, text="Твой результат", bg=CARD, fg=FG,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w")
        self.result_meta = tk.Label(self._result_panel, text="Первая фраза — и ты в эфире", bg=CARD,
                                    fg=MUTED, font=FONT, anchor="w", justify="left")
        self.result_meta.pack(fill="x", pady=(4, 14))
        self.eq = Waveform(self._result_panel, motion=self._motion)
        self.eq.pack(fill="x", pady=(4, 12))
        self.last_phrase = tk.Label(self._result_panel, text="Твоя фраза появится здесь.", bg=CARD, fg=MUTED,
                                    font=("Segoe UI", 12), anchor="nw", justify="left", wraplength=360)
        self.last_phrase.pack(fill="x", pady=(0, 16))
        self._result_error = tk.Label(self._result_panel, text="", bg=CARD, fg=RED,
                                      font=FONT, anchor="w", justify="left", wraplength=360)
        self._result_error.pack(fill="x")
        self.repeat_button = ttk.Button(self._result_panel, text="▶  Прослушать у себя", command=lambda: self._repeat_last(local=True),
                                        style="Accent.TButton")
        self.repeat_button.pack(fill="x", pady=(4, 6))
        self.repeat_button.state(["disabled"])
        self.repeat_output = ttk.Button(self._result_panel, text="Повторить на выход", command=self._repeat_last)
        self.repeat_output.pack(fill="x", pady=(0, 6))
        self.repeat_output.state(["disabled"])
        self.test_button = ttk.Button(self._result_panel, text="Проверить выбранный голос", command=self._test_voice)
        self.test_button.pack(fill="x")
        self.text_button = ttk.Button(self._result_panel, text="Написать текст →", command=self._show_text_input)
        self.text_button.pack(fill="x", pady=(8, 0))
        self.footer_hint = tk.Label(self._pages["studio"], text="", bg=BG, fg=MUTED, font=FONT_SMALL,
                                    anchor="w", justify="left")
        self.footer_hint.pack(fill="x", pady=(10, 5))
        self._connection = tk.Label(self._pages["studio"], bg=BG, fg=GREEN, text="",
                                    font=FONT_SMALL, anchor="w", justify="left")
        self._connection.pack(fill="x", pady=(0, 8))
        ttk.Button(self._pages["studio"], text="Микрофон и выход →", command=lambda: self._show_page("settings")).pack(anchor="w", pady=(0, 8))

        voices = self._pages["voices"]
        tk.Label(voices, text="Найди своё звучание", bg=BG, fg=FG, font=("Segoe UI", 23, "bold"), wraplength=310, justify="left").pack(anchor="w", pady=(8, 8))
        self._voices_intro = tk.Label(voices, text="Онлайн-голоса, офлайн-модели и твоя собственная коллекция.",
                                      bg=BG, fg=MUTED, font=FONT, justify="left", anchor="w")
        self._voices_intro.pack(fill="x", pady=(0, 20))
        for title, text, button_text, action, color in (
            ("Локально. Всегда рядом.", "Каталог Piper, импорт .onnx + .onnx.json и загрузка по ссылке.\nПосле скачивания голоса работают без интернета.",
             "Открыть локальные голоса", self._show_local_voices, GREEN),
            ("Бот Максим и Fish Audio", "Выбирай голос из библиотеки или добавь его по ссылке.\nСинтез работает через твой API-ключ Fish Audio.",
             "Открыть Fish Audio", self._show_fish_dialog, ACCENT),
            ("ElevenLabs", "Добавь ключ и Voice ID в настройках сервиса.\nДля озвучки выбери ElevenLabs в списке голосов.",
             "Настроить ElevenLabs", self._show_eleven_dialog, "#ffb8cb"),
        ):
            panel = tk.Frame(voices, bg=CARD, padx=22, pady=22)
            panel.pack(fill="x", pady=(0, 14))
            tk.Label(panel, text=title, bg=CARD, fg=color, font=("Segoe UI", 16, "bold")).pack(anchor="w")
            description = tk.Label(panel, text=text, bg=CARD, fg=MUTED, font=FONT, justify="left", anchor="w")
            description.pack(fill="x", pady=10)
            description.bind("<Configure>", lambda event, widget=description: widget.configure(wraplength=max(200, event.width)))
            ttk.Button(panel, text=button_text, command=action).pack(anchor="w")

        main = self._pages["settings"]
        main.grid_columnconfigure(0, weight=1)
        tk.Label(main, text="Всё под твой голос", bg=BG, fg=FG,
                 font=("Segoe UI", 23, "bold"), wraplength=310, justify="left").grid(row=0, column=0, sticky="w", pady=(8, 20))

        # ----- устройства -----
        card = self._card(main, "1 · УСТРОЙСТВА", 1, accent=ACCENT)
        card.grid_columnconfigure(1, weight=1)
        for col in (0, 2):
            card.grid_columnconfigure(col, minsize=118)

        self._label(card, "Микрофон (твой)").grid(row=0, column=0, sticky="w", pady=5)
        self.input_var = tk.StringVar()
        self.input_combo = self._combo(card, [], 40)
        self.input_combo.grid(row=0, column=1, sticky="ew", padx=(8, 8), pady=5)
        self.input_combo.bind("<<ComboboxSelected>>", self._on_input_changed)
        refresh_btn = ttk.Button(card, text="Обновить", command=self._refresh_devices)
        refresh_btn.grid(row=0, column=2, sticky="ew", pady=5)

        self._label(card, "Выход (кабель)").grid(row=1, column=0, sticky="w", pady=5)
        self.output_var = tk.StringVar()
        self.output_combo = self._combo(card, [], 40)
        self.output_combo.grid(row=1, column=1, sticky="ew", padx=(8, 8), pady=5)
        self.output_combo.bind("<<ComboboxSelected>>", self._on_output_changed)
        test_btn = ttk.Button(card, text="Тест", command=self._test_voice)
        test_btn.grid(row=1, column=2, sticky="ew", pady=5)

        hint_frame = tk.Frame(card, bg=CARD)
        hint_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 2))
        hint_frame.grid_columnconfigure(0, weight=1)
        self.cable_hint = tk.Label(hint_frame, text="", bg=CARD, fg=MUTED, font=FONT_SMALL,
                                   anchor="w", justify="left", wraplength=700)
        self.cable_hint.grid(row=0, column=0, sticky="ew")
        self.copy_btn = ttk.Button(hint_frame, text="Скопировать", width=13, command=self._copy_mic_name)
        self.copy_btn.grid(row=0, column=1, padx=(8, 4))
        self.help_btn = ttk.Button(hint_frame, text="Как настроить", width=14, command=self._show_help)
        self.help_btn.grid(row=0, column=2, padx=(0, 0))

        self._label(card, "Мониторинг").grid(row=3, column=0, sticky="w", pady=(8, 3))
        self.monitor_var = tk.StringVar()
        self.monitor_combo = self._combo(card, [], 40)
        self.monitor_combo.grid(row=3, column=1, sticky="ew", padx=(8, 8), pady=(8, 3))
        self.monitor_combo.bind("<<ComboboxSelected>>", self._on_monitor_changed)
        self.monitor_check_var = tk.BooleanVar(value=bool(self.cfg.get("monitor_enabled", True)))
        self.monitor_check = ttk.Checkbutton(card, text="Слышать себя", variable=self.monitor_check_var,
                                             command=self._on_any_change)
        self.monitor_check.grid(row=3, column=2, sticky="w", pady=(8, 3))

        # ----- голос и клавиша -----
        card2 = self._card(main, "2 · ГОЛОС И КЛАВИША", 2, accent=ACCENT2)
        card2.grid_columnconfigure(1, weight=1)
        card2.grid_columnconfigure(3, weight=1)

        self._label(card2, "Распознавание").grid(row=0, column=0, sticky="w", pady=5)
        self.engine_var = tk.StringVar()
        self.engine_combo = self._combo(card2, list(STT_ENGINE_CHOICES.keys()), 26)
        self.engine_combo.grid(row=0, column=1, sticky="ew", padx=(8, 16), pady=5)
        self.engine_combo.bind("<<ComboboxSelected>>", self._on_engine_changed)

        self._label(card2, "Язык речи").grid(row=0, column=2, sticky="w", pady=5)
        self.stt_lang_var = tk.StringVar()
        self.stt_lang_combo = self._combo(card2, [f"{label}  ({code})" for code, label in STT_LANGS], 24)
        self.stt_lang_combo.grid(row=0, column=3, sticky="ew", padx=(8, 0), pady=5)
        self.stt_lang_combo.bind("<<ComboboxSelected>>", self._on_stt_lang_changed)
        self.stt_lang_map = {f"{label}  ({code})": code for code, label in STT_LANGS}

        self._label(card2, "Голос выбирается в студии", muted=True).grid(row=1, column=0, columnspan=2, sticky="w", pady=5)

        self._label(card2, "Язык озвучки").grid(row=1, column=2, sticky="w", pady=5)
        self.voice_var = tk.StringVar()
        self.voice_combo = self._combo(card2, [label for _l, _t, label in VOICE_PRESETS], 28)
        self.voice_combo.grid(row=1, column=3, sticky="ew", padx=(8, 0), pady=5)
        self.voice_combo.bind("<<ComboboxSelected>>", self._on_voice_changed)

        self._label(card2, "Клавиша").grid(row=2, column=0, sticky="w", pady=5)
        self.hotkey_var = tk.StringVar()
        self.hotkey_combo = self._combo(card2, HOTKEYS, 22)
        self.hotkey_combo.grid(row=2, column=1, sticky="ew", padx=(8, 16), pady=5)
        self.hotkey_combo.bind("<<ComboboxSelected>>", self._on_hotkey_changed)

        self._label(card2, "Режим").grid(row=2, column=2, sticky="w", pady=5)
        self.mode_var = tk.StringVar()
        self.mode_combo = self._combo(card2, list(MODE_LABELS.values()), 28)
        self.mode_combo.grid(row=2, column=3, sticky="ew", padx=(8, 0), pady=5)
        self.mode_combo.bind("<<ComboboxSelected>>", self._on_mode_changed)

        vol_frame = tk.Frame(card2, bg=CARD)
        vol_frame.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(7, 0))
        vol_frame.grid_columnconfigure(1, weight=1)
        self._label(vol_frame, "Громкость робота").grid(row=0, column=0, sticky="w")
        self.volume_var = tk.DoubleVar(value=float(self.cfg.get("volume", 100)))
        self.volume_scale = ttk.Scale(vol_frame, from_=20, to=150, variable=self.volume_var,
                                      command=lambda _v: self._on_volume_changed(), length=260)
        self.volume_scale.grid(row=0, column=1, sticky="w", padx=(12, 8))
        self.volume_label = tk.Label(vol_frame, text="100%", bg=CARD, fg=MUTED, font=FONT_SMALL, width=5)
        self.volume_label.grid(row=0, column=2, sticky="w")
        self.local_btn = ttk.Button(vol_frame, text="Локальные голоса", command=self._show_local_voices)
        self.local_btn.grid(row=0, column=3, sticky="e", padx=(0, 8))

        speed_frame = tk.Frame(card2, bg=CARD)
        speed_frame.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        self._label(speed_frame, "Темп речи").grid(row=0, column=0, sticky="w")
        self.rate_var = tk.StringVar(value=f"{speech_rate(self.cfg.get('speech_rate', 1)):.2f}×")
        rate_combo = self._combo(speed_frame, [f"{rate:.2f}×" for rate in (0.8, 1.0, 1.1, 1.2, 1.3, 1.5)], 7)
        rate_combo.configure(textvariable=self.rate_var)
        rate_combo.grid(row=0, column=1, sticky="ew", padx=(12, 20))
        rate_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_any_change())
        self.fast_var = tk.BooleanVar(value=self.cfg.get("fast_response", False))
        ttk.Checkbutton(speed_frame, text="Быстрый отклик", variable=self.fast_var,
                         command=self._on_any_change).grid(row=0, column=2, sticky="w")

        # ----- статус и лог -----
        card3 = self._card(main, "3 · ЖУРНАЛ", 3, expand=True, accent=GREEN)
        self.vu = ttk.Progressbar(card3, style="VU.Horizontal.TProgressbar", maximum=100, length=170)
        self.vu.pack(fill="x")

        log_frame = tk.Frame(card3, bg=CARD)
        log_frame.pack(fill="both", expand=True, pady=(10, 0))
        log_frame.grid_columnconfigure(0, weight=1)
        log_frame.grid_rowconfigure(0, weight=1)
        self.log_text = tk.Text(log_frame, bg="#0b0e14", fg=FG, insertbackground=FG, relief="flat",
                                wrap="word", font=FONT_MONO, height=8, state="disabled",
                                padx=10, pady=8, highlightthickness=0)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scroll.set)
        for tag, color in (("info", MUTED), ("good", GREEN), ("warn", ORANGE),
                           ("error", RED), ("user", ACCENT), ("time", "#5f6b7e")):
            self.log_text.tag_configure(tag, foreground=color)

        ttk.Button(main, text="Как подключить Discord и игры →", command=self._show_help).grid(row=4, column=0, sticky="ew", pady=12)
        self._responsive_grid(card, columns=3)
        self._responsive_grid(card2, columns=4)
        self._responsive_grid(hint_frame, columns=3)
        self._responsive_grid(vol_frame, columns=4)
        self._responsive_grid(speed_frame, columns=3)
        self._show_page("studio", animate=False)

        for combo, var in (
            (self.input_combo, self.input_var),
            (self.output_combo, self.output_var),
            (self.monitor_combo, self.monitor_var),
            (self.engine_combo, self.engine_var),
            (self.stt_lang_combo, self.stt_lang_var),
            (self.provider_combo, self.provider_var),
            (self.voice_combo, self.voice_var),
            (self.hotkey_combo, self.hotkey_var),
            (self.mode_combo, self.mode_var),
        ):
            combo.configure(textvariable=var)

        self._populate_combos()
        self._update_provider_ui()
        self._update_hint()
        self._update_footer_hint()
        self._sync_studio()

    def _responsive_grid(self, frame, columns):
        layout = [(widget, widget.grid_info()) for widget in frame.grid_slaves()]
        state = {"compact": None}

        def resize(width):
            compact = width < 680
            if state["compact"] == compact:
                return
            state["compact"] = compact
            for column in range(columns):
                frame.grid_columnconfigure(column, weight=0, minsize=0)
            if compact:
                frame.grid_columnconfigure(0, weight=1)
                for row, (widget, info) in enumerate(sorted(layout, key=lambda item: (int(item[1]["row"]), int(item[1]["column"])))):
                    widget.grid(row=row, column=0, columnspan=1, sticky="ew", padx=0, pady=(3, 5))
            else:
                frame.grid_columnconfigure(1, weight=1)
                if columns == 4:
                    frame.grid_columnconfigure(3, weight=1)
                for widget, info in layout:
                    widget.grid(**{key: value for key, value in info.items() if key != "in"})
            if frame is self.copy_btn.master:
                self._update_hint()

        self._responsive_calls.append(resize)

    def _resize_studio(self, event):
        width = max(1, event.width)
        self._brand.configure(font=("Segoe UI", 16 if width < 440 else 21, "bold"))
        self._viewport.itemconfigure(self._page_window, width=width)
        narrow = width < 460
        if getattr(self, "_tiles_narrow", None) != narrow:
            self._tiles_narrow = narrow
            for index, (tile, _label, _color) in enumerate(self._voice_tiles):
                tile.grid(row=index if narrow else index // 2, column=0 if narrow else index % 2,
                          columnspan=2 if narrow else 1, padx=0 if narrow else (0, 8))
        compact = width < 810
        if getattr(self, "_studio_compact", None) != compact:
            self._studio_compact = compact
            if compact:
                self._studio_actions.pack(fill="x", before=self._studio_row, pady=(0, 12))
            else:
                self._studio_actions.pack_forget()
            for widget in (self._voice_panel, self._result_panel):
                widget.grid_forget()
            self._studio_row.grid_columnconfigure(0, weight=1, uniform="studio")
            self._studio_row.grid_columnconfigure(1, weight=0 if compact else 1, uniform="" if compact else "studio")
            self._voice_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 0 if compact else 8), pady=(0, 12 if compact else 0))
            self._result_panel.grid(row=1 if compact else 0, column=0 if compact else 1, sticky="nsew",
                                    padx=(0 if compact else 8, 0))
        for callback in self._responsive_calls:
            callback(width - 48)
        for widget in (self.last_phrase, self._result_error, self.result_meta, self._voice_setup):
            widget.configure(wraplength=max(240, (width - 48) if compact else width // 2 - 65))
        self.footer_hint.configure(wraplength=max(240, width - 32))
        self._connection.configure(wraplength=max(240, width - 32))
        self._voices_intro.configure(wraplength=max(240, width - 20))
        self.cable_hint.configure(wraplength=max(240, width - 62) if compact else max(240, width - 370))

    def _scroll_studio(self, event):
        if event.widget.winfo_toplevel() is not self.root:
            return
        if isinstance(event.widget, (tk.Text, ttk.Combobox, ttk.Treeview)):
            return
        self._viewport.yview_scroll(-int(event.delta / 120), "units")

    def _scroll_focused_control(self, event):
        widget = event.widget
        if not str(widget).startswith(f"{self._page_host}.") or not widget.winfo_ismapped():
            return
        top = widget.winfo_rooty() - self._viewport.winfo_rooty()
        bottom = top + widget.winfo_height()
        height = self._viewport.winfo_height()
        if top < 0 or bottom > height:
            offset = top if top < 0 else bottom - height + 6
            self._viewport.yview_moveto(self._viewport.yview()[0] + offset / max(1, self._page_host.winfo_height()))

    def _jump_to_result(self):
        self.root.update_idletasks()
        y = self._studio_row.winfo_y() + self._result_panel.winfo_y()
        self._viewport.yview_moveto(y / max(1, self._page_host.winfo_height()))
        self._viewport.focus_set()

    def _show_page(self, name, animate=True):
        if self._page_animation is not None:
            self.root.after_cancel(self._page_animation)
            self._page_animation = None
        for key, page in self._pages.items():
            page.pack_forget()
            self._nav_buttons[key].configure(style="Selected.Nav.TButton" if key == name else "Nav.TButton")
        page = self._pages[name]
        page.pack(fill="x")
        self._current_page = name
        self._viewport.yview_moveto(0)
        if self._motion and animate:
            started = time.monotonic()

            def step():
                progress = min(1, (time.monotonic() - started) / .18)
                self._viewport.coords(self._page_window, 0, round(9 * (1 - progress) ** 3))
                self._page_animation = self.root.after(16, step) if progress < 1 else None

            step()
        else:
            self._viewport.coords(self._page_window, 0, 0)

    def _select_voice(self, label):
        self.provider_var.set(label)
        self._on_provider_changed()

    def _record_click(self):
        if self.cfg.get("mode") == "realtime":
            if self._realtime is not None:
                self._stop_everything()
                self._realtime_suspended = True
                self._stop_realtime()
            else:
                self._realtime_suspended = False
                self._start_realtime()
            self._sync_studio()
        elif self.recorder.recording:
            self._stop_recording()
        elif self._orb_state in ("think", "speak"):
            self._stop_everything()
        else:
            self._start_recording()

    def _sync_studio(self):
        if not hasattr(self, "stage"):
            return
        state = self._orb_state
        if self.cfg.get("mode") == "realtime":
            button = "Ⅱ  Пауза микрофона" if self._realtime else "●  Слушать непрерывно"
            hint = "Автоматическая запись · ответ после паузы"
        elif state == "listen":
            button, hint = "■  Завершить запись", "Ещё одно нажатие — распознать и озвучить"
        elif state in ("think", "speak"):
            button, hint = "■  Остановить", "Esc также отменяет обработку и воспроизведение"
        else:
            button, hint = "●  Начать запись", "Нажми, скажи фразу, нажми ещё раз"
        self.stage.set_state(state, button, hint)
        selected = self.provider_var.get()
        for tile, label, color in self._voice_tiles:
            active = selected == label
            tile.configure(bg=blend(CARD2, color, .18) if active else CARD2,
                           highlightbackground=color if active else BORDER,
                           fg=color if active else FG)
        if self._last_audio is None:
            self.repeat_button.state(["disabled"])
            self.repeat_output.state(["disabled"])
        else:
            self.repeat_button.state(["!disabled"])
            self.repeat_output.state(["!disabled"])
        if self._job_error:
            self.result_meta.configure(text="Не получилось. Проверь сообщение ниже.", fg=RED)
        elif state == "think":
            self.result_meta.configure(text="Готовлю фразу. Совсем скоро…", fg=ACCENT2)
        elif state == "speak":
            message = "Прослушивание · только у тебя" if self._previewing else "Воспроизвожу на выбранный выход"
            self.result_meta.configure(text=message, fg=GREEN)
        elif state == "listen" and self.recorder.recording:
            self.result_meta.configure(text="Записываю фразу…", fg=ORANGE)
        elif self._last_audio is not None:
            audio, sr = self._last_audio
            rate = speech_rate(self.cfg.get("speech_rate", 1))
            self.result_meta.configure(text=f"Готово к повтору · {len(audio) / sr / rate:.1f} с · {rate:.2f}×", fg=GREEN)
        elif state == "listen":
            self.result_meta.configure(text="Слушаю микрофон…", fg=ORANGE)
        else:
            self.result_meta.configure(text="Начни с записи или набери текст", fg=MUTED)

    # ---------- заполнение списков ----------
    def _display(self, dev: Device, star: bool = False) -> str:
        return ("★ " if star else "") + dev.label

    def _populate_combos(self) -> None:
        self._loading = True
        try:
            ins = ae.inputs(self.devices)
            self.input_map = {self._display(d): d for d in ins}
            self.input_combo.configure(values=list(self.input_map.keys()))
            if self.input_dev and self._display(self.input_dev) in self.input_map:
                self.input_var.set(self._display(self.input_dev))
            elif ins:
                self.input_var.set(self._display(ins[0]))

            outs = ae.outputs(self.devices)
            self.output_map = {}
            for dev in outs:
                is_virtual = ae._rule_for_output(dev.name) is not None
                self.output_map[self._display(dev, star=is_virtual)] = dev
            self.output_combo.configure(values=list(self.output_map.keys()))
            if self.output_dev:
                for text, dev in self.output_map.items():
                    if dev.index == self.output_dev.index:
                        self.output_var.set(text)
                        break

            physical = [d for d in outs if ae._rule_for_output(d.name) is None]
            self.monitor_map = {"(не использовать)": None}
            for dev in physical:
                self.monitor_map[self._display(dev)] = dev
            self.monitor_combo.configure(values=list(self.monitor_map.keys()))
            if self.monitor_dev:
                for text, dev in self.monitor_map.items():
                    if dev is not None and dev.index == self.monitor_dev.index:
                        self.monitor_var.set(text)
                        break
            else:
                self.monitor_var.set("(не использовать)")

            if self.cfg.get("stt_engine") == "vosk":
                self.engine_var.set("Vosk (офлайн)")
            elif self.cfg.get("stt_engine") == "gigaam":
                size = str(self.cfg.get("gigaam_model", "v4-e2e-rnnt"))
                label = next(
                    (text for text, (engine, model) in STT_ENGINE_CHOICES.items()
                     if engine == "gigaam" and model == size),
                    "GigaAM v4 (локально, пунктуация)",
                )
                self.engine_var.set(label)
            elif self.cfg.get("stt_engine") == "whisper":
                size = str(self.cfg.get("whisper_model", "small"))
                label = next(
                    (text for text, (engine, model) in STT_ENGINE_CHOICES.items()
                     if engine == "whisper" and model == size),
                    "Whisper small (локально)",
                )
                self.engine_var.set(label)
            else:
                self.engine_var.set("Google (онлайн)")
            self.stt_lang_var.set(self._stt_lang_display(self.cfg.get("stt_lang", "ru-RU")))

            provider = str(self.cfg.get("tts_provider", "google"))
            provider = LEGACY_PROVIDER.get(provider, provider)
            if provider == "google":
                provider = LEGACY_VOICE_PROVIDER.get(str(self.cfg.get("google_voice", "female")), "google")
            self._refresh_provider_values()
            fish_label = None
            if provider == "fish_voice":
                voice_id = str(self.cfg.get("fish_voice_id") or "")
                fish_label = next(
                    (label for label, voice in self.fish_label_map.items() if voice["id"] == voice_id),
                    None,
                )
            local_label = None
            if provider == "piper_custom":
                local_id = str(self.cfg.get("piper_custom_voice") or "")
                local_label = next(
                    (label for label, vid in self.local_label_map.items() if vid == local_id),
                    None,
                )
            self.provider_var.set(
                local_label
                or fish_label
                or TTS_CHOICE_BY_PROVIDER.get(provider, "Google (женский)")
            )
            self.voice_var.set(_voice_display(self.cfg.get("tts_lang", "ru"), self.cfg.get("tts_tld", "ru")))

            self.hotkey_var.set(self.cfg.get("hotkey", "F8") if self.cfg.get("hotkey") in HOTKEYS else "F8")
            self.mode_var.set(MODE_LABELS.get(str(self.cfg.get("mode", "hold")), MODE_LABELS["hold"]))
            self.volume_var.set(float(self.cfg.get("volume", 100)))
            self.volume_label.configure(text=f"{int(float(self.cfg.get('volume', 100)))}%")
        finally:
            self._loading = False

    def _stt_lang_display(self, code: str) -> str:
        for lang, label in STT_LANGS:
            if lang == code:
                return f"{label}  ({lang})"
        return f"Русский  (ru-RU)"

    def _provider_labels(self) -> list[str]:
        """Базовые голоса + скачанные локальные + сохранённые голоса Fish Audio."""
        labels = list(TTS_CHOICES.keys())
        self.fish_label_map = {}
        self.local_label_map = {}
        for vid in piper_downloaded_voices():
            if vid in FIXED_PIPER_VOICES:
                continue
            title = piper_voice_info(vid)[0]
            label = f"Локально: {title}"
            while label in labels or label in self.local_label_map:
                label += " ·"
            self.local_label_map[label] = vid
            labels.append(label)
        voices = list(self.fish_voices)
        saved_id = str(self.cfg.get("fish_voice_id") or "").strip()
        if saved_id and saved_id != FISH_MAKSIM_VOICE and not any(
            str(v.get("id") or "") == saved_id for v in voices
        ):
            saved_title = str(self.cfg.get("fish_voice_title") or "").strip() or f"Голос {saved_id[:8]}"
            voices.append({"id": saved_id, "title": saved_title})
        for voice in voices:
            voice_id = str(voice.get("id") or "").strip()
            title = str(voice.get("title") or "Без названия").strip() or "Без названия"
            if not voice_id or voice_id == FISH_MAKSIM_VOICE:
                continue
            label = f"Fish: {title}"
            while label in labels or label in self.fish_label_map:
                label += " ·"
            self.fish_label_map[label] = {"id": voice_id, "title": title}
            labels.append(label)
        return labels

    def _refresh_provider_values(self) -> None:
        labels = self._provider_labels()
        self.provider_combo.configure(values=labels)
        if self.provider_var.get() not in labels:
            self.provider_var.set("Бот Максим")

    def _is_fish_label(self, label: str) -> bool:
        return label == "Бот Максим" or label in self.fish_label_map

    # ---------- старт ----------
    def _open_initial_mic(self) -> None:
        if self.input_dev is None:
            self._log("error", "Не найден ни один микрофон. Подключи микрофон и нажми «Обновить».")
            return
        try:
            self.recorder.open(self.input_dev.index)
            self._log("info", f"Микрофон: {self.input_dev.name} ({self.recorder.sr} Гц)")
        except Exception as exc:
            self._log("error", f"Не удалось открыть микрофон: {exc}")
            self.input_dev = None

    def _start_hotkey(self) -> None:
        if getattr(self, "_hotkey", None) is not None:
            self._hotkey.stop()
            self._hotkey = None
        if self.cfg.get("mode") == "realtime":
            return
        key = self.cfg.get("hotkey", "F8")
        mode = self.cfg.get("mode", "hold")
        self._hotkey = HotkeyWatcher(
            key,
            mode,
            on_start=lambda: self.q.put(("hotkey_start",)),
            on_stop=lambda: self.q.put(("hotkey_stop",)),
        )
        self._hotkey.start()
        log_line(f"Hotkey watcher: {key} ({mode})")

    # ---------- непрерывное слушание ----------
    def _apply_realtime(self) -> None:
        if str(self.cfg.get("mode", "hold")) == "realtime" and not self._realtime_suspended:
            self._start_realtime()
        else:
            self._stop_realtime()

    def _start_realtime(self) -> None:
        if self._closing:
            return
        self._stop_realtime(log=False)
        if not self.recorder.is_open:
            self._log("error", "Для real-time нужен микрофон. Выбери его в списке и нажми «Обновить».")
            return
        listener = RealtimeListener(
            self.recorder,
            on_speech=lambda audio, sr: self.q.put(("realtime_audio", audio, sr, listener)),
            log=lambda level, msg: self.q.put(("log", level, msg)),
            silence_ms=int(self.cfg.get("realtime_silence_ms", 600)),
            min_ms=int(self.cfg.get("realtime_min_ms", 320)),
            max_s=float(self.cfg.get("realtime_max_s", 20)),
        )
        self._realtime = listener
        listener.start()
        self._set_status("listen", "СЛУШАЮ ФОН…")
        self._log(
            "good",
            "Real-time включён: говори обычные фразы, робот сам ответит после паузы. "
            "Клавиша не нужна.",
        )

    def _stop_realtime(self, log: bool = True) -> None:
        listener, self._realtime = self._realtime, None
        self._realtime_busy = False
        with self._listen_lock:
            self._listen_pauses.clear()
        if listener is not None:
            listener.stop()
            if log:
                self._log("info", "Real-time выключен.")
                self._set_status("ready", "ГОТОВ")

    def _pause_listening(self, job: int) -> None:
        """Ставит real-time на паузу, пока робот говорит (защита от эха)."""
        with self._listen_lock:
            listener = self._realtime
            if listener is None or not listener.running or job != self._job:
                return
            if job not in self._listen_pauses:
                listener.pause()
                self._listen_pauses[job] = listener

    def _resume_listening(self, job: int) -> None:
        with self._listen_lock:
            listener = self._listen_pauses.pop(job, None)
            if listener is None or listener is not self._realtime:
                return
            if any(item is listener for item in self._listen_pauses.values()):
                return
            listener.resume()

    def _new_job(self) -> int:
        self._cancel.set()
        self.player.stop()
        if getattr(self, "_text_job", None) is not None:
            self._set_text_status("Озвучка отменена.")
            self._text_job = None
        self._job += 1
        self._cancel = threading.Event()
        self._job_error = False
        if hasattr(self, "_result_error"):
            self._result_error.configure(text="")
            self.eq.playback = None
        self._pause_listening(self._job)
        with self._listen_lock:
            self._listen_pauses = {job: listener for job, listener in self._listen_pauses.items()
                                   if job == self._job}
        return self._job

    def _post_for(self, job: int, *event) -> None:
        self.q.put(("job", job, event))

    def _on_realtime_speech(self, audio: np.ndarray, sr: int) -> None:
        if self._closing or self._realtime is None or self._realtime_busy or self._listen_pauses:
            return
        cfg = self._read_cfg_snapshot()
        if str(cfg.get("mode", "hold")) != "realtime":
            return
        self._realtime_busy = True
        job = self._new_job()
        cfg["_cancel"] = self._cancel
        self._set_status("think", "РАСПОЗНАЮ…")
        threading.Thread(
            target=self._process_audio,
            args=(audio, sr, cfg, job),
            daemon=True,
        ).start()

    def _welcome(self) -> None:
        self._log("info", "Привет! Выбери микрофон, кабель и жми «Проверить голос».")
        self._update_cable_report()
        self._log(
            "info",
            "Речь распознаёт GigaAM локально (с пунктуацией) или Whisper — "
            "первый раз скачается модель, дальше интернет не нужен.",
        )
        self._log(
            "info",
            "Голос — «Бот Максим» и другие голоса Fish Audio, мужские офлайн-голоса или Google.",
        )
        self._log(
            "info",
            "Кнопка «Текст → голос» открывает мини-окно: набери фразу — робот озвучит её без микрофона.",
        )

    def _update_cable_report(self) -> None:
        info = ae.virtual_info(self.devices, self.output_dev)
        if info:
            rule, mic = info
            self._cable_title = rule.title
            self._cable_mic = mic if mic != "?" else None
            if self._cable_mic:
                self._log("good", f"Виртуальный микрофон: «{self._cable_mic}». Выбери его в Discord и игре.")
            else:
                self._log("warn", "Виртуальный кабель найден, но его микрофон не виден системе. Перезапусти ПК.")
        else:
            self._cable_title = None
            self._cable_mic = None
            self._log("warn", "Виртуальный кабель не выбран. Голос будет слышен только в наушниках/колонках.")

    # ---------- обработчики изменений ----------
    def _on_input_changed(self, _event=None) -> None:
        if self._loading:
            return
        dev = self.input_map.get(self.input_var.get())
        if dev is None or (self.input_dev is not None and dev.index == self.input_dev.index):
            return
        old = self.input_dev
        self._stop_everything()
        self._stop_realtime(log=False)
        try:
            self.recorder.open(dev.index)
            self.input_dev = dev
            self._log("info", f"Микрофон: {dev.name} ({self.recorder.sr} Гц)")
        except Exception as exc:
            self._log("error", f"Не удалось открыть «{dev.name}»: {exc}")
            if old is not None:
                try:
                    self.recorder.open(old.index)
                except Exception:
                    pass
                self.input_dev = old if self.recorder.is_open else None
            self.input_var.set(self._display(self.input_dev) if self.input_dev else "")
        self._on_any_change()
        self._apply_realtime()

    def _on_output_changed(self, _event=None) -> None:
        if self._loading:
            return
        self.output_dev = self.output_map.get(self.output_var.get())
        self._update_hint()
        self._on_any_change()
        if self.output_dev is not None and ae._rule_for_output(self.output_dev.name) is None:
            self._log("warn", "Выбран обычный выход, а не виртуальный кабель — в Discord голос не попадёт.")
        elif self._cable_mic:
            self._log("good", f"Выход в Discord: «{self._cable_mic}».")

    def _on_monitor_changed(self, _event=None) -> None:
        if self._loading:
            return
        self.monitor_dev = self.monitor_map.get(self.monitor_var.get())
        self._on_any_change()

    def _on_engine_changed(self, _event=None) -> None:
        if self._loading:
            return
        engine, model = STT_ENGINE_CHOICES.get(self.engine_var.get(), ("google", None))
        if engine == "gigaam":
            title = "GigaAM v4" if str(model).startswith("v4") else "GigaAM v3"
            self._log(
                "info",
                f"{title}: локально, ~240 МБ, с пунктуацией. Модель скачается один раз, "
                "дальше интернет не нужен. Понимает русский и английский.",
            )
        elif engine == "whisper":
            size_hint = {
                "small": "~490 МБ",
                "medium": "~1.5 ГБ",
                "large-v3-turbo": "~1.6 ГБ",
            }.get(str(model), "")
            self._log(
                "info",
                f"Whisper «{model}»: первый раз скачается модель {size_hint}, дальше всё офлайн. "
                "Это самый точный вариант для русской речи — со смехом, эмоциями и матом.",
            )
        elif engine == "vosk":
            self._log("info", "Vosk: при первом запуске скачается модель ~50 МБ. Интернет не нужен после этого.")
        self._warn_stt_language()
        self._on_any_change()
        self._warm_stt()

    def _warm_stt(self) -> None:
        cfg = dict(self.cfg)
        if cfg["stt_engine"] != "gigaam":
            return

        def worker() -> None:
            try:
                self.stt.prepare(cfg["stt_engine"], cfg["stt_lang"], cfg["gigaam_model"])
            except (STTError, OSError) as exc:
                self._post("log", "warn", f"Подготовка распознавания: {exc}")

        threading.Thread(target=worker, daemon=True, name="stt-warmup").start()

    def _warn_stt_language(self) -> None:
        engine, _model = STT_ENGINE_CHOICES.get(self.engine_var.get(), ("google", None))
        if engine not in ("gigaam", "vosk"):
            return
        lang = self.stt_lang_map.get(self.stt_lang_var.get(), "ru-RU")
        if lang.split("-")[0] in ("ru", "en"):
            return
        name = "GigaAM" if engine == "gigaam" else "Vosk"
        self._log(
            "warn",
            f"{name} понимает только русский и английский. Для этого языка "
            "выбери Whisper или Google.",
        )

    def _on_stt_lang_changed(self, _event=None) -> None:
        if self._loading:
            return
        lang = self.stt_lang_map.get(self.stt_lang_var.get(), "ru-RU")
        prefix = lang if lang in {code for code, _t, _l in VOICE_PRESETS} else lang.split("-")[0]
        supported = {code for code, _t, _l in VOICE_PRESETS}
        if prefix in supported:
            current = self._voice_pair()
            if current[0] != prefix:
                for code, tld, label in VOICE_PRESETS:
                    if code == prefix:
                        self.voice_var.set(label)
                        break
        self._warn_stt_language()
        self._on_any_change()

    def _on_provider_changed(self, _event=None) -> None:
        if self._loading:
            return
        self._update_provider_ui()
        label = self.provider_var.get()
        if label == "ElevenLabs" and not self.cfg.get("elevenlabs_key"):
            self._log("warn", "Для ElevenLabs нужен API-ключ. Нажми «Настроить ElevenLabs».")
        elif self._is_fish_label(label) and not self.cfg.get("fish_api_key"):
            self._log("warn", "Для голосов Fish Audio нужен бесплатный ключ. Нажми «Настроить Fish Audio».")
        elif self._is_fish_label(label):
            voice = self.fish_label_map.get(label)
            name = voice["title"] if voice else "Бот Максим (голос Кавы)"
            self._log("info", f"Голос Fish Audio: {name}. Нажми «Проверить голос».")
        elif label != "Google (женский)":
            self._log("info", f"Голос: {label}. Нажми «Проверить голос».")
        else:
            self._log("info", "Голос: Google (женский). Нажми «Проверить голос».")
        self._warn_male_language()
        self._on_any_change()
        self._sync_studio()

    def _warn_male_language(self) -> None:
        label = self.provider_var.get()
        if label in self.local_label_map:
            vid = self.local_label_map[label]
            voice_lang = piper_voice_info(vid)[1]
            if self._voice_pair()[0] != voice_lang:
                self._log(
                    "warn",
                    f"Этот локальный голос говорит по-{voice_lang}. "
                    "Выбери подходящий «Язык озвучки» или другой голос.",
                )
            return
        if label in ("Google (женский)", "ElevenLabs") or self._is_fish_label(label):
            return
        lang, _tld = self._voice_pair()
        if lang != "ru":
            self._log("warn", "Мужские голоса сейчас только русские. Для другого языка озвучки будет использован Google.")

    def _update_provider_ui(self) -> None:
        label = self.provider_var.get()
        if label == "ElevenLabs":
            self.help_key.configure(text="Настроить ElevenLabs", command=self._show_eleven_dialog)
            self.help_key.state(["!disabled"])
        elif self._is_fish_label(label):
            voice = self.fish_label_map.get(label)
            text = "Настроить Fish Audio" if not voice else "Голос Fish Audio"
            self.help_key.configure(text=text, command=self._show_fish_dialog)
            self.help_key.state(["!disabled"])
        elif label in self.local_label_map:
            self.help_key.configure(text="Локальные голоса", command=self._show_local_voices)
            self.help_key.state(["!disabled"])
        else:
            self.help_key.configure(text="Каталог локальных голосов" if label != "Google (женский)" else "О голосах и сервисах →",
                                    command=self._show_local_voices if label != "Google (женский)" else lambda: self._show_page("voices"))
            self.help_key.state(["!disabled"])
        service = None
        if self._is_fish_label(label) and not self.cfg.get("fish_api_key"):
            service = "Fish Audio"
        elif label == "ElevenLabs" and not self.cfg.get("elevenlabs_key"):
            service = "ElevenLabs"
        if service:
            self._voice_setup.configure(text=f"Для {service} нужен API-ключ. Для озвучки без ключа выбери Piper или Google.")
            self._voice_setup.pack(fill="x", before=self.help_key, pady=(8, 0))
        else:
            self._voice_setup.pack_forget()

    def _on_voice_changed(self, _event=None) -> None:
        if self._loading:
            return
        self._warn_male_language()
        self._on_any_change()
        self._sync_studio()

    def _on_hotkey_changed(self, _event=None) -> None:
        if self._loading:
            return
        self._stop_everything()
        self._on_any_change()
        self._start_hotkey()
        self._update_footer_hint()
        self._log("info", f"Клавиша: {self.cfg.get('hotkey')}")

    def _on_mode_changed(self, _event=None) -> None:
        if self._loading:
            return
        self._realtime_suspended = False
        self._on_any_change()
        self._stop_everything()
        self._apply_realtime()
        self._start_hotkey()
        self._update_footer_hint()
        self._sync_studio()

    def _on_volume_changed(self) -> None:
        self.volume_label.configure(text=f"{int(float(self.volume_var.get()))}%")
        if self._loading:
            return
        self._on_any_change()

    def _on_any_change(self) -> None:
        if self._loading:
            return
        self._read_ui()
        self._schedule_save()

    def _read_ui(self) -> None:
        lang, tld = self._voice_pair()
        engine, model = STT_ENGINE_CHOICES.get(self.engine_var.get(), ("google", None))
        label = self.provider_var.get()
        local_voice = self.local_label_map.get(label)
        fish_voice = self.fish_label_map.get(label)
        if local_voice:
            provider = "piper_custom"
            self.cfg["piper_custom_voice"] = local_voice
        elif fish_voice:
            provider = "fish_voice"
            self.cfg["fish_voice_id"] = fish_voice["id"]
            self.cfg["fish_voice_title"] = fish_voice["title"]
        else:
            provider = TTS_CHOICES.get(label, "google")
            if provider == "fish_maksim":
                self.cfg["fish_voice_id"] = FISH_MAKSIM_VOICE
                self.cfg["fish_voice_title"] = FISH_MAKSIM_TITLE
        self.cfg.update(
            {
                "input_device": _ref(self.input_dev),
                "output_device": _ref(self.output_dev),
                "monitor_device": _ref(self.monitor_dev),
                "monitor_enabled": bool(self.monitor_check_var.get()),
                "volume": int(float(self.volume_var.get())),
                "speech_rate": speech_rate(self.rate_var.get().removesuffix("×")),
                "fast_response": bool(self.fast_var.get()),
                "stt_engine": engine,
                "stt_lang": self.stt_lang_map.get(self.stt_lang_var.get(), "ru-RU"),
                "whisper_model": model if engine == "whisper" else str(self.cfg.get("whisper_model", "small")),
                "gigaam_model": model if engine == "gigaam" else str(self.cfg.get("gigaam_model", "v4-e2e-rnnt")),
                "tts_provider": provider,
                "google_voice": "female",
                "tts_lang": lang,
                "tts_tld": tld,
                "hotkey": self.hotkey_var.get(),
                "mode": MODE_BY_LABEL.get(self.mode_var.get(), "hold"),
            }
        )

    def _schedule_save(self) -> None:
        if self._save_after_id is not None:
            try:
                self.root.after_cancel(self._save_after_id)
            except Exception:
                pass
        self._save_after_id = self.root.after(350, self._save_now)

    def _save_now(self) -> None:
        self._save_after_id = None
        save_config(self.cfg)

    def _voice_pair(self) -> tuple[str, str]:
        label = self.voice_var.get()
        for lang, tld, text in VOICE_PRESETS:
            if text == label:
                return lang, tld
        return self.cfg.get("tts_lang", "ru"), self.cfg.get("tts_tld", "ru")

    def _update_hint(self) -> None:
        if self.output_dev is None:
            self._cable_mic = None
            self._cable_title = None
            self.cable_hint.configure(
                text="Выход не выбран. Нажми «Обновить» или выбери виртуальный кабель в списке.",
                fg=RED,
            )
            self.copy_btn.grid_remove()
            self._connection.configure(text="●  Выбери виртуальный кабель в настройках", fg=ORANGE)
            return
        info = ae.virtual_info(self.devices, self.output_dev)
        if info:
            rule, mic = info
            self._cable_title = rule.title
            self._cable_mic = mic if mic and mic != "?" else None
            if mic and mic != "?":
                self.cable_hint.configure(
                    text=f"✓ В Discord и в игре выбери микрофон:  «{mic}»",
                    fg=GREEN,
                )
                self.copy_btn.grid()
                self._connection.configure(text=f"●  Выход подключён · {rule.title}", fg=GREEN)
            else:
                self.cable_hint.configure(
                    text="✓ Кабель выбран, но его микрофон не найден. Перезапусти ПК или переустанови VB-CABLE.",
                    fg=ORANGE,
                )
                self.copy_btn.grid_remove()
                self._connection.configure(text="●  Кабель выбран · микрофон кабеля не найден", fg=ORANGE)
        else:
            self._cable_mic = None
            self._cable_title = None
            self.cable_hint.configure(
                text="⚠ Это обычный выход, не виртуальный кабель: голос услышишь только ты, в Discord он не попадёт.",
                fg=ORANGE,
            )
            self.copy_btn.grid_remove()
            self._connection.configure(text="●  Вывод в наушники · для Discord выбери кабель", fg=ORANGE)

    def _update_footer_hint(self) -> None:
        key = self.cfg.get("hotkey", "F8")
        mode = self.cfg.get("mode")
        if mode == "realtime":
            text = "Слушаю постоянно: говори — робот ответит после паузы. Клавиша не нужна."
        elif mode == "toggle":
            text = f"{key} — нажми, говори, нажми ещё раз. Робот озвучит."
        else:
            text = f"{key} — удерживай и говори. Отпусти — робот озвучит."
        self.footer_hint.configure(text=text)

    def _copy_mic_name(self) -> None:
        if not self._cable_mic:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self._cable_mic)
            self._log("good", f"Скопировано: {self._cable_mic}")
        except Exception:
            pass

    # ---------- журнал и статус ----------
    def _log(self, level: str, message: str) -> None:
        if self._closing:
            return
        try:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", time.strftime("%H:%M:%S  "), "time")
            self.log_text.insert("end", message + "\n", level if level in ("info", "good", "warn", "error", "user") else "info")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        except Exception:
            pass
        log_line(f"{level.upper()}: {message}")
        if level == "error":
            self._job_error = True
            self._result_error.configure(text=message)
            if self._text_job == self._job:
                self._set_text_status(message, RED)
            self._set_status("error", "ОШИБКА")
            if self._current_page == "studio" and getattr(self, "_studio_compact", False):
                self._jump_to_result()

    def _set_status(self, kind: str, text: str) -> None:
        styles = {
            "ready": ("#1b2433", MUTED),
            "listen": ("#3a2a12", ORANGE),
            "think": ("#241c3f", ACCENT2),
            "speak": ("#12301f", GREEN),
            "error": ("#3a1717", RED),
        }
        bg, fg = styles.get(kind, styles["ready"])
        self._orb_state = kind if kind in styles else "ready"
        try:
            self.status_label.configure(text=f"●  {text}", bg=bg, fg=fg)
            self._sync_studio()
        except Exception:
            pass

    def _post(self, *event) -> None:
        self.q.put(event)

    def _set_text_status(self, message: str, color: str = MUTED) -> None:
        label = getattr(self, "_text_status_label", None)
        if label is None:
            return
        try:
            if label.winfo_exists():
                label.configure(text=message, fg=color)
        except tk.TclError:
            pass

    def _pump(self) -> None:
        if self._closing:
            return
        try:
            while True:
                event = self.q.get_nowait()
                if event[0] == "job":
                    if event[1] != self._job:
                        continue
                    event = event[2]
                kind = event[0]
                if kind == "log":
                    self._log(event[1], event[2])
                elif kind == "status":
                    self._set_status(event[1], event[2])
                elif kind == "last_audio":
                    self._last_audio = (event[1], event[2])
                    self.eq.reveal(event[3])
                    self.last_phrase.configure(text=event[4], fg=FG)
                    self._sync_studio()
                elif kind == "playback_visual":
                    self.eq.playback = event[1:4]
                    self._previewing = event[4]
                elif kind == "text_status":
                    if self._text_job == self._job:
                        self._set_text_status(event[1], event[2])
                elif kind == "hotkey_start":
                    self._start_recording()
                elif kind == "hotkey_stop":
                    self._stop_recording()
                elif kind == "auto_stop":
                    self._stop_recording(auto=True)
                elif kind == "realtime_audio":
                    if event[3] is self._realtime:
                        self._on_realtime_speech(event[1], event[2])
                elif kind == "finished":
                    self._realtime_busy = False
                    self._resume_listening(self._job)
                    self.eq.playback = None
                    if self._text_job == self._job:
                        if not self._job_error:
                            self._set_text_status("Готово. Можно отправить следующую фразу.", GREEN)
                        self._text_job = None
                    self._set_status("error" if self._job_error else "listen" if self._realtime else "ready",
                                     "ОШИБКА" if self._job_error else "СЛУШАЮ…" if self._realtime else "ГОТОВ")
                elif kind == "error_dialog":
                    messagebox.showerror("Robot Voice", event[1])
        except queue.Empty:
            pass
        except Exception as exc:
            log_line(f"UI pump error: {exc}\n{traceback.format_exc()}")
        finally:
            if not self._closing:
                self._pump_call = self.root.after(40, self._pump)

    def _tick(self) -> None:
        if self._closing:
            return
        listening = self._orb_state == "listen"
        level = min(1.0, max(0.0, self.recorder.level) ** 0.5) if listening else 0.0
        if self.vu.winfo_ismapped():
            self.vu.configure(value=level * 100)
        now = time.monotonic()
        animated = self._orb_state in ("listen", "think", "speak") or now - self.eq.since < .5
        if self._current_page == "studio" and self.root.state() != "iconic":
            self.stage.animate(now, level)
            self.eq.draw(now, level, self._orb_state)
        self._tick_call = self.root.after(33 if animated and self._motion else 100, self._tick)

    # ---------- запись и озвучка ----------
    def _beep(self, freq: float) -> None:
        if not self.monitor_check_var.get() or self.monitor_dev is None:
            return
        play_once(make_tone(freq, 55.0, 48000, 0.10), 48000, self.monitor_dev.index, 0.7)

    def _start_recording(self) -> None:
        if self._closing:
            return
        if str(self.cfg.get("mode", "hold")) == "realtime":
            return
        if not self.recorder.is_open:
            self._log("error", "Микрофон не открыт. Выбери устройство в списке.")
            if self._hotkey is not None:
                self._hotkey.reset()
            return
        if self.recorder.recording:
            return
        self._new_job()
        try:
            self.recorder.start()
        except Exception as exc:
            self._log("error", f"Не удалось начать запись: {exc}")
            if self._hotkey is not None:
                self._hotkey.reset()
            return
        self._set_status("listen", "СЛУШАЮ…")
        self._beep(880.0)

    def _stop_recording(self, auto: bool = False) -> None:
        if str(self.cfg.get("mode")) == "realtime":
            return
        if not self.recorder.recording and not auto:
            return
        audio, sr = self.recorder.stop()
        self._beep(540.0)
        if auto and getattr(self, "_hotkey", None) is not None:
            self._hotkey.reset()
        if auto and len(audio):
            self._log("warn", "Достигнута максимальная длина фразы — 30 секунд.")
        duration = len(audio) / sr if sr else 0.0
        self.vu.configure(value=0)
        if duration < 0.22:
            if auto:
                self._log("warn", "Максимальная длина фразы — 30 секунд.")
                if getattr(self, "_hotkey", None) is not None:
                    self._hotkey.reset()
            else:
                self._log("info", "Слишком коротко — ничего не услышал.")
            self._set_status("ready", "ГОТОВ")
            return
        job = self._new_job()
        cfg = self._read_cfg_snapshot()
        self._set_status("think", "РАСПОЗНАЮ…")
        threading.Thread(target=self._process_audio, args=(audio, sr, cfg, job), daemon=True).start()

    def _read_cfg_snapshot(self) -> dict:
        self._read_ui()
        return {**self.cfg, "_cancel": self._cancel}

    def _process_audio(
        self,
        audio: np.ndarray,
        sr: int,
        cfg: dict,
        job: int,
    ) -> None:
        cancel = cfg["_cancel"]
        post = lambda *event: self._post_for(job, *event)
        started = time.perf_counter()
        try:
            cleaned = ae.trim_silence(audio, sr)
            if len(cleaned) < int(0.18 * sr):
                post("log", "info", "Тишина — нечего распознавать.")
                return
            text = self.stt.transcribe(
                cleaned,
                sr,
                cfg.get("stt_engine", "gigaam"),
                cfg.get("stt_lang", "ru-RU"),
                cfg.get("whisper_model", "small"),
                cfg.get("gigaam_model", "v4-e2e-rnnt"),
                cancel=cancel,
            )
            if cancel.is_set():
                return
            if not text:
                post("log", "warn", "Не расслышал фразу. Попробуй ближе к микрофону.")
                return
            post("log", "user", f"Ты: {text}")
            stt_time = time.perf_counter() - started

            post("status", "think", "ГОТОВЛЮ ГОЛОС…")
            audio_out, out_sr = self.tts.synth(
                text, cfg, notify=lambda msg: post("log", "info", msg)
            )
            synth_time = time.perf_counter() - started - stt_time
            self._play_job(audio_out, out_sr, cfg, job, phrase=text, started=started,
                           timing=f"распознавание {stt_time:.2f} с · синтез {synth_time:.2f} с")
        except (STTError, TTSError) as exc:
            post("log", "error", str(exc))
        except Exception as exc:
            post("log", "error", f"Ошибка: {exc}")
            log_line(traceback.format_exc())
        finally:
            post("finished")

    def _play_job(self, audio: np.ndarray, sr: int, cfg: dict, job: int, *,
                  started: float, timing: str, phrase: str | None = None, local: bool = False) -> None:
        cancel = cfg["_cancel"]
        if cancel.is_set():
            return
        post = lambda *event: self._post_for(job, *event)
        if local:
            device = self.monitor_dev
            if device is None or ae._rule_for_output(device.name):
                device = ae.preferred_monitor(self.devices)
            targets = [(device.index, .9 * float(cfg.get("volume", 100)) / 100)] if device else []
            notes = []
        else:
            targets, notes = self._output_targets(cfg)
        for note in notes:
            post("log", "warn", note)
        rate = speech_rate(cfg.get("speech_rate", 1.0))
        if cancel.is_set():
            return
        playback = ae.change_tempo(audio, sr, rate)
        peaks = audio_envelope(playback)
        if phrase is not None:
            post("last_audio", audio, sr, peaks, phrase)
        if not targets:
            message = "Выбери обычные наушники в поле «Мониторинг»." if local else "Нет устройства вывода. Выбери кабель или наушники."
            post("log", "error", message)
            return

        output_started = False
        def on_audio(estimated_start: float) -> None:
            nonlocal output_started
            output_started = True
            post("playback_visual", estimated_start, len(playback) / sr, peaks, local)
            post("status", "speak", "ПРОСЛУШИВАЮ" if local else "ГОВОРЮ")
            post("text_status", "Говорю…", GREEN)
            post("log", "info", f"{timing} · до звука ≈ {estimated_start - started:.2f} с · "
                 f"речь {len(playback) / sr:.2f} с ({rate:.2f}×)")

        for error in self.player.play(playback, sr, targets, cancel=cancel,
                                      fast=cfg.get("fast_response", False), on_audio=on_audio):
            post("log", "warn" if output_started else "error", f"Вывод: {error}")

    def _output_targets(self, cfg: dict) -> tuple[list[tuple[int, float]], list[str]]:
        targets: list[tuple[int, float]] = []
        notes: list[str] = []
        volume = max(0.2, min(1.5, float(cfg.get("volume", 100)) / 100.0))

        if self.output_dev is not None:
            gain = ae.output_gain(self.output_dev) * volume
            targets.append((self.output_dev.index, gain))
            if ae._rule_for_output(self.output_dev.name) is None and not getattr(self, "_warned_physical", False):
                self._warned_physical = True
                notes.append("Выход не виртуальный: голос слышишь только ты. Для Discord выбери кабель.")
        if cfg.get("monitor_enabled") and self.monitor_dev is not None:
            if self.output_dev is None or self.monitor_dev.index != self.output_dev.index:
                targets.append((self.monitor_dev.index, 0.9 * volume))
        return targets, notes

    def _test_voice(self) -> None:
        self._read_ui()
        lang = self.cfg.get("tts_lang", "ru")
        text = TEST_PHRASES.get(lang) or TEST_PHRASES["en"]
        self._speak_async(text, cache=True, prefix="Проверка")

    def _repeat_last(self, *, local: bool = False) -> None:
        if self._last_audio is None:
            self._log("info", "Пока нечего повторять.")
            return
        audio, sr = self._last_audio
        if self.recorder.recording:
            self.recorder.stop()
            if self._hotkey is not None:
                self._hotkey.reset()
        job = self._new_job()
        cfg = self._read_cfg_snapshot()
        started = time.perf_counter()
        self._set_status("think", "ГОТОВЛЮ ПОВТОР…")

        def run() -> None:
            try:
                self._play_job(audio, sr, cfg, job, started=started, timing="Повтор", local=local)
            except Exception as exc:
                self._post_for(job, "log", "error", f"Повтор: {exc}")
            finally:
                self._post_for(job, "finished")

        threading.Thread(target=run, daemon=True).start()

    def _speak_async(self, text: str, cache: bool = True, prefix: str = "Робот",
                     overrides: dict | None = None) -> int:
        if self.recorder.recording:
            self.recorder.stop()
            if self._hotkey is not None:
                self._hotkey.reset()
        job = self._new_job()
        cfg = self._read_cfg_snapshot()
        cfg.update(overrides or {})
        self._set_status("think", "ГОТОВЛЮ ГОЛОС…")

        def run() -> None:
            post = lambda *event: self._post_for(job, *event)
            started = time.perf_counter()
            try:
                audio, sr = self.tts.synth(
                    text, cfg, notify=lambda msg: post("log", "info", msg)
                )
                post("log", "user", f"{prefix}: {text}")
                self._play_job(audio, sr, cfg, job, phrase=text if cache else None, started=started,
                               timing=f"синтез {time.perf_counter() - started:.2f} с")
            except TTSError as exc:
                post("log", "error", str(exc))
                post("text_status", str(exc), RED)
            except Exception as exc:
                post("log", "error", f"Ошибка синтеза: {exc}")
                post("text_status", f"Ошибка синтеза: {exc}", RED)
                log_line(traceback.format_exc())
            finally:
                post("finished")

        threading.Thread(target=run, daemon=True).start()
        return job

    def _stop_everything(self) -> None:
        job = self._new_job()
        if self.recorder.recording:
            self.recorder.stop()
        if getattr(self, "_hotkey", None) is not None:
            self._hotkey.reset()
        if self._realtime is not None:
            self._realtime_busy = False
            self._resume_listening(job)
            if not self._realtime.running:
                self._start_realtime()
            self._set_status("listen", "СЛУШАЮ…")
        else:
            self._set_status("ready", "ГОТОВ")

    # ---------- обновление устройств ----------
    def _refresh_devices(self) -> None:
        self._stop_everything()
        self._stop_realtime(log=False)
        self.recorder.close()
        self._log("info", "Обновляю список устройств…")
        old_input = self.input_dev
        old_output = self.output_dev
        old_monitor = self.monitor_dev
        self.devices = ae.list_devices()

        self.input_dev = ae.find_device(self.devices, _ref(old_input), "input") or ae.preferred_input(self.devices)
        self.output_dev = ae.find_device(self.devices, _ref(old_output), "output")
        if self.output_dev is None:
            cable = ae.preferred_cable(self.devices)
            self.output_dev = cable[0] if cable else ae.preferred_monitor(self.devices)
        self.monitor_dev = ae.find_device(self.devices, _ref(old_monitor), "output") or ae.preferred_monitor(self.devices)
        if self.monitor_dev is not None and self.output_dev is not None and self.monitor_dev.index == self.output_dev.index:
            self.monitor_dev = None

        self._populate_combos()
        self._update_hint()
        self._update_provider_ui()

        if self.input_dev is not None:
            try:
                self.recorder.open(self.input_dev.index)
                self._log("good", f"Микрофон: {self.input_dev.name}")
            except Exception as exc:
                self._log("error", f"Микрофон не открылся: {exc}")
                self.input_dev = None
        self._update_cable_report()
        self._on_any_change()
        self._apply_realtime()

    # ---------- локальные голоса ----------
    def _preview_local_voice(self, voice_id: str) -> None:
        lang = piper_voice_info(voice_id)[1]
        text = TEST_PHRASES.get(lang) or TEST_PHRASES["en"]
        self._speak_async(text, cache=False, prefix="Локальный голос", overrides={
            "tts_provider": "piper_custom", "piper_custom_voice": voice_id, "tts_lang": lang,
        })

    def _show_local_voices(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("Локальные голоса")
        win.configure(bg=BG)
        self._center_dialog(win, 900, 750)
        win.transient(self.root)
        win.grab_set()

        tk.Label(win, text="Локальные голоса без API-ключей", bg=BG, fg=FG,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=18, pady=(16, 2))
        tk.Label(
            win,
            text="Голоса Piper работают офлайн. Скачай голос из каталога или добавь свою модель "
                 "(.onnx + .onnx.json) — файлом или по ссылке из интернета. Потом нажми «Выбрать».",
            bg=BG, fg=MUTED, font=FONT_SMALL, wraplength=820, justify="left",
        ).pack(anchor="w", padx=18)

        table = tk.Frame(win, bg=BG)
        table.pack(fill="both", expand=True, padx=18, pady=12)
        tree = ttk.Treeview(
            table,
            columns=("voice", "lang", "size", "status"),
            show="headings",
            style="Local.Treeview",
            height=11,
            takefocus=False,
        )
        tree.heading("voice", text="Голос")
        tree.heading("lang", text="Язык")
        tree.heading("size", text="Размер")
        tree.heading("status", text="Статус")
        tree.column("voice", width=400, anchor="w")
        tree.column("lang", width=100, anchor="w")
        tree.column("size", width=90, anchor="e")
        tree.column("status", width=140, anchor="w")
        scroll = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        table.grid_columnconfigure(0, weight=1)
        table.grid_rowconfigure(0, weight=1)

        lang_names = {
            "ru": "Русский", "en": "English", "de": "Deutsch", "fr": "Français",
            "es": "Español", "it": "Italiano", "pl": "Polski", "uk": "Українська",
            "tr": "Türkçe",
        }
        status_label = tk.Label(win, text="", bg=BG, fg=MUTED, font=FONT_SMALL,
                                anchor="w", justify="left", wraplength=820)
        status_label.pack(fill="x", padx=18)

        def row_values(vid: str) -> tuple[str, str, str, str]:
            try:
                title, lang, _gender, size = piper_voice_info(vid)
            except TTSError:
                return vid, "?", "—", "файл не найден"
            exists = piper_downloaded(vid)
            if piper_is_custom(vid):
                state_text = "своя модель" if exists else "файл не найден"
            else:
                state_text = "скачан" if exists else "не скачан"
            size_text = f"~{size} МБ" if size else "—"
            return title, lang_names.get(lang, lang), size_text, state_text

        for vid in all_piper_voice_ids():
            tree.insert("", "end", iid=vid, values=row_values(vid))

        def selected() -> str | None:
            picked = tree.selection()
            return picked[0] if picked else None

        def refresh_row(vid: str) -> None:
            if tree.exists(vid):
                tree.item(vid, values=row_values(vid))
            else:
                tree.insert("", "end", iid=vid, values=row_values(vid))

        buttons = tk.Frame(win, bg=BG)
        buttons.pack(fill="x", padx=18, pady=(6, 14))
        download_btn = ttk.Button(buttons, text="Скачать")
        download_btn.pack(side="left")
        delete_btn = ttk.Button(buttons, text="Удалить")
        delete_btn.pack(side="left", padx=8)
        import_btn = ttk.Button(buttons, text="Импорт модели…")
        import_btn.pack(side="left")
        url_btn = ttk.Button(buttons, text="По ссылке…")
        url_btn.pack(side="left", padx=8)
        ttk.Button(buttons, text="Закрыть", command=win.destroy).pack(side="right")
        select_btn = ttk.Button(buttons, text="Выбрать", style="Accent.TButton")
        select_btn.pack(side="right", padx=8)
        preview_btn = ttk.Button(buttons, text="Прослушать")
        preview_btn.pack(side="right")

        state = {"busy": None, "message": "", "error": None, "done": None, "row": None}

        def update_buttons(_event=None) -> None:
            vid = selected()
            exists = bool(vid and piper_downloaded(vid))
            custom = bool(vid and piper_is_custom(vid))
            busy = state["busy"] is not None
            download_btn.state(["disabled"] if (not vid or exists or custom or busy) else ["!disabled"])
            delete_btn.state(["!disabled"] if (vid and (exists or custom) and not busy) else ["disabled"])
            select_btn.state(["!disabled"] if (exists and not busy) else ["disabled"])
            preview_btn.state(["!disabled"] if (exists and not busy) else ["disabled"])
            import_btn.state(["disabled"] if busy else ["!disabled"])
            url_btn.state(["disabled"] if busy else ["!disabled"])

        def start_task(task, message: str, row_vid: str | None = None) -> None:
            state.update(busy="task", message=message, error=None, done=None, row=row_vid)
            update_buttons()
            win.after(150, poll)

            def worker() -> None:
                try:
                    state["done"] = task(lambda msg: state.__setitem__("message", msg))
                except Exception as exc:  # noqa: BLE001
                    state["error"] = str(exc)
                finally:
                    state["busy"] = None

            threading.Thread(target=worker, daemon=True).start()

        def poll() -> None:
            if not win.winfo_exists():
                return
            if state["busy"] is not None:
                status_label.configure(text=state["message"] or "Загружаю…", fg=MUTED)
                win.after(150, poll)
                return
            vid = state["done"]
            row_vid = state["row"]
            if vid:
                state["done"] = None
                state["row"] = None
                refresh_row(vid)
                try:
                    title = piper_voice_info(vid)[0]
                except TTSError:
                    title = vid
                status_label.configure(text=f"Готово: {title}. Нажми «Выбрать».", fg=GREEN)
                self._refresh_provider_values()
                if tree.exists(vid):
                    tree.selection_set(vid)
                    tree.see(vid)
            if state["error"]:
                status_label.configure(text=f"Ошибка: {state['error']}", fg=RED)
                state["error"] = None
                state["row"] = None
                if row_vid:
                    refresh_row(row_vid)
            update_buttons()

        def download() -> None:
            vid = selected()
            if not vid or state["busy"] is not None or piper_downloaded(vid) or piper_is_custom(vid):
                return
            tree.item(vid, values=(*row_values(vid)[:3], "скачиваю…"))
            start_task(lambda notify: piper_download(vid, notify=notify) and vid,
                       "Скачиваю голос…", row_vid=vid)

        def delete() -> None:
            vid = selected()
            if not vid or state["busy"] is not None or not (piper_downloaded(vid) or piper_is_custom(vid)):
                return
            custom = piper_is_custom(vid)
            try:
                title = piper_voice_info(vid)[0]
            except TTSError:
                title = vid
            question = (
                f"Удалить свою модель «{title}»?\nФайлы модели будут удалены из приложения."
                if custom else
                f"Удалить локальный голос «{title}»?\nЕго можно будет скачать снова."
            )
            if not messagebox.askyesno("Удалить голос", question, parent=win):
                return
            try:
                piper_delete(vid)
            except TTSError as exc:
                status_label.configure(text=str(exc), fg=RED)
                return
            if custom:
                if tree.exists(vid):
                    tree.delete(vid)
            else:
                refresh_row(vid)
            if self.local_label_map.get(self.provider_var.get()) == vid:
                self.cfg["piper_custom_voice"] = ""
                self.provider_var.set("Мужской ассистент")
                self._on_provider_changed()
            self._refresh_provider_values()
            status_label.configure(text="Голос удалён.", fg=MUTED)
            update_buttons()

        def choose() -> None:
            vid = selected()
            if not vid or not piper_downloaded(vid):
                status_label.configure(text="Сначала скачай или загрузи голос.", fg=ORANGE)
                return
            self._refresh_provider_values()
            label = next((l for l, v in self.local_label_map.items() if v == vid), None)
            if vid in FIXED_PIPER_VOICES:
                label = TTS_CHOICE_BY_PROVIDER[{
                    "ru_RU-denis-medium": "piper_denis", "ru_RU-dmitri-medium": "piper_dmitri",
                    "ru_RU-ruslan-medium": "piper_ruslan",
                }[vid]]
            if label is None:
                status_label.configure(text="Не удалось добавить голос в список. Закрой и открой окно заново.", fg=RED)
                return
            self.provider_var.set(label)
            title, lang = piper_voice_info(vid)[0], piper_voice_info(vid)[1]
            preset = next((name for code, _tld, name in VOICE_PRESETS if code == lang), None)
            if preset:
                self.voice_var.set(preset)
            self._on_provider_changed()
            self._log("good", f"Локальный голос: {title}. Нажми «Проверить голос».")
            win.destroy()

        def preview(_event=None) -> None:
            vid = selected()
            if not vid or not piper_downloaded(vid):
                status_label.configure(text="Сначала скачай или загрузи голос.", fg=ORANGE)
                return
            status_label.configure(text="Играю голос…", fg=MUTED)
            self._preview_local_voice(vid)

        def import_model() -> None:
            if state["busy"] is not None:
                return
            path = filedialog.askopenfilename(
                parent=win, title="Выбери модель Piper (.onnx)",
                filetypes=[("Голос Piper", "*.onnx"), ("Все файлы", "*.*")],
            )
            if not path:
                return
            onnx_path = Path(path)
            cfg_path = Path(str(onnx_path) + ".json")
            if not cfg_path.exists():
                cfg_path_str = filedialog.askopenfilename(
                    parent=win, title="Выбери файл настроек .onnx.json",
                    initialdir=str(onnx_path.parent),
                    filetypes=[("Настройки Piper", "*.json"), ("Все файлы", "*.*")],
                )
                if not cfg_path_str:
                    return
                cfg_path = Path(cfg_path_str)
            title = simpledialog.askstring(
                "Своя модель голоса", "Название голоса в приложении:",
                initialvalue=onnx_path.stem, parent=win,
            )
            if title is None:
                return
            title = title.strip() or onnx_path.stem
            start_task(
                lambda notify: piper_import_model(onnx_path, cfg_path, title=title, notify=notify),
                f"Загружаю модель «{title}»…",
            )

        def download_url() -> None:
            if state["busy"] is not None:
                return
            dlg = tk.Toplevel(win)
            dlg.title("Скачать голос по ссылке")
            dlg.configure(bg=BG)
            self._center_dialog(dlg, 680, 350)
            dlg.transient(win)
            dlg.grab_set()

            tk.Label(dlg, text="Скачать модель голоса из интернета", bg=BG, fg=FG,
                     font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=18, pady=(16, 2))
            tk.Label(
                dlg,
                text="Вставь прямую ссылку на файл модели .onnx (например, с Hugging Face). "
                     "Файл настроек .onnx.json скачается автоматически, если он лежит рядом "
                     "(по адресу ссылка + .json); другую ссылку можно указать ниже.",
                bg=BG, fg=MUTED, font=FONT_SMALL, wraplength=640, justify="left",
            ).pack(anchor="w", padx=18)

            form = tk.Frame(dlg, bg=BG)
            form.pack(fill="x", padx=18, pady=12)
            form.grid_columnconfigure(1, weight=1)
            url_var = tk.StringVar()
            cfg_var = tk.StringVar()
            title_var = tk.StringVar()
            rows = (
                ("Ссылка на .onnx", url_var),
                ("Ссылка на .onnx.json", cfg_var),
                ("Название голоса", title_var),
            )
            for row, (label_text, var) in enumerate(rows):
                tk.Label(form, text=label_text, bg=BG, fg=FG, font=FONT).grid(
                    row=row, column=0, sticky="w", pady=5)
                entry = ttk.Entry(form, textvariable=var, width=58)
                entry.grid(row=row, column=1, sticky="ew", padx=(10, 0), pady=5)
                self._prepare_entry(entry)
                if row == 0:
                    dlg.after(120, entry.focus_set)
            tk.Label(form, text="(необязательно)", bg=BG, fg=MUTED, font=FONT_SMALL).grid(
                row=1, column=1, sticky="w", padx=(10, 0), pady=(0, 2))
            dlg_status = tk.Label(dlg, text="", bg=BG, fg=RED, font=FONT_SMALL, anchor="w",
                                  justify="left", wraplength=640)
            dlg_status.pack(fill="x", padx=18)

            def submit(_event=None) -> None:
                url = url_var.get().strip()
                if not url:
                    dlg_status.configure(text="Вставь ссылку на файл .onnx.")
                    return
                try:
                    model_url, config_url = validate_piper_urls(url, cfg_var.get().strip() or None)
                except TTSError as exc:
                    dlg_status.configure(text=str(exc))
                    return
                title = title_var.get().strip()
                dlg.destroy()
                try:
                    win.grab_set()
                except tk.TclError:
                    pass
                start_task(
                    lambda notify: piper_download_url(
                        model_url, config_url, title=title or None, notify=notify),
                    "Скачиваю модель из интернета…",
                )

            dlg_buttons = tk.Frame(dlg, bg=BG)
            dlg_buttons.pack(fill="x", padx=18, pady=(8, 16))
            ttk.Button(dlg_buttons, text="Скачать и добавить", style="Accent.TButton",
                       command=submit).pack(side="left")
            ttk.Button(dlg_buttons, text="Отмена", command=dlg.destroy).pack(side="right")
            dlg.bind("<Return>", lambda _e: submit())
            dlg.bind("<Escape>", lambda _e: dlg.destroy())

        tree.bind("<<TreeviewSelect>>", update_buttons)
        tree.bind("<Double-1>", preview)
        download_btn.configure(command=download)
        delete_btn.configure(command=delete)
        import_btn.configure(command=import_model)
        url_btn.configure(command=download_url)
        select_btn.configure(command=choose)
        preview_btn.configure(command=preview)
        update_buttons()

    # ---------- текст в голос ----------
    def _show_text_input(self) -> None:
        """Мини-окно: набрал текст — робот озвучил его выбранным голосом в Discord и игры."""
        if self._text_win is not None and self._text_win.winfo_exists():
            self._text_win.deiconify()
            self._text_win.lift()
            self._text_win.attributes("-topmost", True)
            if self._text_input is not None:
                self._text_input.focus_set()
            return

        win = tk.Toplevel(self.root)
        win.title("Текст в голос")
        win.configure(bg=BG)
        self._center_dialog(win, 620, 330)
        win.minsize(360, 330)
        win.attributes("-topmost", True)
        self._text_win = win

        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=14)
        tk.Label(body, text="Текст в голос", bg=BG, fg=FG,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w")
        voice_name = self.provider_var.get() or "выбранный голос"
        description = tk.Label(
            body,
            text=f"Напиши фразу — робот озвучит её голосом «{voice_name}» в Discord и играх. "
                 "Голосовые клавиши и микрофон продолжают работать как раньше.",
            bg=BG, fg=MUTED, font=FONT_SMALL, wraplength=580, justify="left",
        )
        description.pack(fill="x", pady=(3, 9))

        entry_frame = tk.Frame(body, bg=CARD2, highlightbackground=BORDER, highlightthickness=1)
        entry_frame.pack(fill="both", expand=True)
        entry_frame.grid_columnconfigure(0, weight=1)
        entry_frame.grid_rowconfigure(0, weight=1)
        text = tk.Text(
            entry_frame, height=5, bg=CARD2, fg=FG, insertbackground=FG, relief="flat",
            wrap="word", font=FONT, padx=10, pady=8, highlightthickness=0,
        )
        text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(entry_frame, orient="vertical", command=text.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        text.configure(yscrollcommand=scroll.set)
        self._text_input = text

        status = tk.Label(
            body, text="Enter — озвучить · Shift+Enter — новая строка · Esc — закрыть",
            bg=BG, fg=MUTED, font=FONT_SMALL, anchor="w", justify="left", wraplength=580,
        )
        status.pack(fill="x", pady=(8, 8))
        def wrap_labels(event):
            for label in (description, status):
                label.configure(wraplength=event.width)

        body.bind("<Configure>", wrap_labels)
        self._text_status_label = status

        buttons = tk.Frame(body, bg=BG)
        buttons.pack(fill="x")
        send_btn = ttk.Button(buttons, text="Озвучить", style="Accent.TButton")
        send_btn.pack(side="left")
        clear_btn = ttk.Button(buttons, text="Очистить")
        clear_btn.pack(side="left", padx=8)
        close_btn = ttk.Button(buttons, text="Закрыть")
        close_btn.pack(side="right")

        def close() -> None:
            try:
                win.destroy()
            except tk.TclError:
                pass
            self._text_win = None
            self._text_input = None
            self._text_status_label = None
            self._text_job = None

        def clear() -> None:
            text.delete("1.0", "end")
            status.configure(text="Введи текст фразы.", fg=MUTED)
            text.focus_set()

        def send(_event=None):
            phrase = " ".join(text.get("1.0", "end").strip().split())
            if not phrase:
                status.configure(text="Введи текст фразы.", fg=ORANGE)
                text.focus_set()
                return "break"
            if len(phrase) > 1500:
                status.configure(text="Слишком длинный текст: максимум 1500 символов.", fg=ORANGE)
                text.focus_set()
                return "break"
            self._text_job = self._speak_async(phrase, cache=True, prefix="Текст")
            status.configure(text="Озвучиваю выбранным голосом…", fg=GREEN)
            text.tag_add("sel", "1.0", "end-1c")
            text.focus_set()
            return "break"

        def on_return(event):
            if event.state & 0x0001:  # Shift+Enter — перенос строки
                return None
            return send()

        text.bind("<Return>", on_return)
        text.bind("<KP_Enter>", on_return)
        send_btn.configure(command=send)
        clear_btn.configure(command=clear)
        close_btn.configure(command=close)
        win.protocol("WM_DELETE_WINDOW", close)
        def escape(_event):
            close()
            return "break"

        win.bind("<Escape>", escape)
        win.after(80, text.focus_set)

    # ---------- инструкция ----------
    def _show_help(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("Как вывести голос в Discord и игры")
        win.configure(bg=BG)
        win.geometry("720x650")
        win.transient(self.root)

        header = tk.Frame(win, bg=BG)
        header.pack(fill="x", padx=18, pady=(16, 8))
        tk.Label(header, text="Настройка за 2 минуты", bg=BG, fg=FG,
                 font=("Segoe UI", 16, "bold")).pack(anchor="w")
        tk.Label(header, text="Приложение уже говорит в виртуальный микрофон — осталось выбрать его в Discord.",
                 bg=BG, fg=MUTED, font=FONT, wraplength=660, justify="left").pack(anchor="w", pady=(3, 0))

        text = tk.Text(win, bg=CARD, fg=FG, relief="flat", wrap="word", font=FONT,
                       padx=16, pady=14, highlightthickness=0, height=22)
        text.pack(fill="both", expand=True, padx=18, pady=(6, 10))
        text.tag_configure("h", foreground=ACCENT, font=("Segoe UI", 11, "bold"))
        text.tag_configure("good", foreground=GREEN)
        text.tag_configure("warn", foreground=ORANGE)

        mic = self._cable_mic or "(виртуальный микрофон не найден)"
        out = self.output_dev.name if self.output_dev else "(не выбран)"
        if self._cable_mic:
            text.insert("end", "Что уже сделано\n", "h")
            text.insert("end", f"• Приложение выводит голос в: {out}\n")
            text.insert("end", f"• В Discord и игре нужно выбрать микрофон: ", "warn")
            text.insert("end", f"{mic}\n\n", "good")
            text.insert("end", "Discord\n", "h")
            text.insert("end",
                        "1. Открой Discord → Настройки → Голос и видео.\n"
                        "2. «Устройство ввода»: выбери ")
            text.insert("end", f"{mic}", "good")
            text.insert("end", " (не «Default»).\n"
                        "3. Выключи «Шумоподавление» (Krisp) и «Эхо-подавление», иначе робот будет обрезаться.\n"
                        "4. Ниже включи «Проверить микрофон» — произнеси фразу с нажатой клавишей. Зелёная полоска должна двигаться.\n\n")
            text.insert("end", "Игры (CS2, Dota 2, PUBG, Valorant и т.д.)\n", "h")
            text.insert("end", "В настройках звука выбери устройство ввода ")
            text.insert("end", f"{mic}", "good")
            text.insert("end", ". Это тот же виртуальный микрофон.\n\n")
            text.insert("end", "Важно\n", "h")
            text.insert("end", "• Твой настоящий микрофон остаётся выбранным в этом приложении.\n"
                        "• В Discord выбирается виртуальный микрофон, а не физический.\n"
                        "• Задержка 1–3 секунды — это нормально: сначала распознаётся речь, потом синтезируется голос.\n"
                        "• Кнопка «Повторить» озвучит последнюю фразу ещё раз.\n")
        else:
            text.insert("end", "Нужен виртуальный микрофон\n", "h")
            text.insert("end",
                        "Самый простой вариант — бесплатный VB-CABLE:\n"
                        "1. Нажми «Скачать VB-CABLE» ниже.\n"
                        "2. Распакуй архив и запусти VBCABLE_Setup_x64.exe от имени администратора.\n"
                        "3. Перезагрузи компьютер.\n"
                        "4. Вернись в приложение и нажми «Обновить» — появится «CABLE Input».\n\n"
                        "Если установлен Steam, приложение обычно находит «Steam Streaming Microphone» автоматически — "
                        "тогда ничего устанавливать не нужно, просто нажми «Обновить».\n\n")
            text.insert("end", "После установки\n", "h")
            text.insert("end",
                        "В Discord → Настройки → Голос и видео выбери устройство ввода "
                        "«CABLE Output (VB-Audio Virtual Cable)» и выключи шумоподавление.\n")
        text.configure(state="disabled")

        buttons = tk.Frame(win, bg=BG)
        buttons.pack(fill="x", padx=18, pady=(0, 16))
        ttk.Button(buttons, text="Скачать VB-CABLE", command=lambda: webbrowser.open(CABLE_ZIP)).pack(side="left")
        ttk.Button(buttons, text="Сайт VB-CABLE", command=lambda: webbrowser.open(CABLE_SITE)).pack(side="left", padx=8)
        if self._cable_mic:
            ttk.Button(buttons, text="Скопировать имя микрофона", command=self._copy_mic_name).pack(side="left")
        ttk.Button(buttons, text="Закрыть", command=win.destroy).pack(side="right")

    def _center_dialog(self, win: tk.Toplevel, width: int, height: int) -> None:
        self.root.update_idletasks()
        screen_w, screen_h = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        width, height = min(width, screen_w - 24), min(height, screen_h - 80)
        x = max(0, min(screen_w - width - 12, self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2))
        y = max(0, min(screen_h - height - 65, self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2))
        win.geometry(f"{width}x{height}+{x}+{y}")

    def _prepare_entry(self, entry: ttk.Entry) -> None:
        """Ctrl+A/C/X/V и меню по правой кнопке для поля ввода."""
        def select_all(_event=None):
            entry.selection_range(0, "end")
            entry.icursor("end")
            return "break"

        def selected_text() -> str:
            try:
                return entry.selection_get()
            except tk.TclError:
                return ""

        def copy(_event=None):
            text = selected_text()
            if text:
                entry.clipboard_clear()
                entry.clipboard_append(text)
            return "break"

        def cut(_event=None):
            text = selected_text()
            if text:
                entry.clipboard_clear()
                entry.clipboard_append(text)
                entry.delete("sel.first", "sel.last")
            return "break"

        def paste(_event=None):
            try:
                text = entry.clipboard_get()
            except tk.TclError:
                return "break"
            # ключи и id копируют с переносами строк — убираем их при вставке
            text = text.replace("\r", "").replace("\n", "").replace("\t", "")
            if entry.selection_present():
                entry.delete("sel.first", "sel.last")
            entry.insert("insert", text)
            return "break"

        # Ctrl+A/C/X/V по кодам клавиш: работает и в русской раскладке,
        # где Tk присылает keysym "??" вместо латинской буквы.
        def on_key(event):
            if not (event.state & 0x4):      # нет Ctrl
                return None
            code = event.keycode
            if code == 65:      # A
                return select_all()
            if code == 67:      # C
                return copy()
            if code == 86:      # V
                return paste()
            if code == 88:      # X
                return cut()
            return None

        entry.bind("<KeyPress>", on_key)
        entry.bind("<Control-Insert>", copy)
        entry.bind("<Shift-Insert>", paste)

        menu = tk.Menu(entry, tearoff=0, bg=CARD2, fg=FG, activebackground=ACCENT,
                       activeforeground="#ffffff", bd=0, relief="flat")
        menu.add_command(label="Вырезать", command=cut)
        menu.add_command(label="Копировать", command=copy)
        menu.add_command(label="Вставить", command=paste)
        menu.add_separator()
        menu.add_command(label="Выделить всё", command=select_all)

        def show_menu(event):
            try:
                entry.focus_set()
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return "break"

        entry.bind("<Button-3>", show_menu)

    def _show_fish_dialog(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("Fish Audio")
        win.configure(bg=BG)
        self._center_dialog(win, 640, 500)
        win.transient(self.root)
        win.grab_set()

        tk.Label(win, text="Бот Максим и другие голоса", bg=BG, fg=FG,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=18, pady=(16, 2))
        tk.Label(win, text="Голоса Fish Audio. Нужен бесплатный API-ключ; ключ хранится локально "
                           "в config.json. Голос можно выбрать из списка, вставить его ID или ссылку fish.audio/m/<ID>.",
                 bg=BG, fg=MUTED, font=FONT_SMALL, wraplength=595, justify="left").pack(anchor="w", padx=18)

        form = tk.Frame(win, bg=BG)
        form.pack(fill="x", padx=18, pady=12)
        form.grid_columnconfigure(1, weight=1)
        key_var = tk.StringVar(value=self.cfg.get("fish_api_key", ""))
        model_var = tk.StringVar(value=self.cfg.get("fish_model", "s3-pro-free"))
        saved_voice_id = str(self.cfg.get("fish_voice_id") or "").strip() or FISH_MAKSIM_VOICE
        id_var = tk.StringVar(value=saved_voice_id)
        dialog_voices: list[dict] = [dict(v) for v in self.fish_voices]
        voice_labels: dict[str, str] = {}

        tk.Label(form, text="API-ключ", bg=BG, fg=FG, font=FONT).grid(row=0, column=0, sticky="w", pady=5)
        show_var = tk.BooleanVar(value=not bool(key_var.get()))
        key_entry = ttk.Entry(form, textvariable=key_var, width=46, show="" if show_var.get() else "•")
        key_entry.grid(row=0, column=1, sticky="ew", padx=(10, 0), pady=5)
        self._prepare_entry(key_entry)
        win.after(150, key_entry.focus_set)

        def toggle_key() -> None:
            key_entry.configure(show="" if show_var.get() else "•")

        ttk.Checkbutton(form, text="Показать", variable=show_var, command=toggle_key).grid(
            row=0, column=2, padx=(8, 0))

        tk.Label(form, text="Модель", bg=BG, fg=FG, font=FONT).grid(row=1, column=0, sticky="w", pady=5)
        model_entry = ttk.Entry(form, textvariable=model_var, width=46)
        model_entry.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(10, 0), pady=5)
        self._prepare_entry(model_entry)

        tk.Label(form, text="Голос", bg=BG, fg=FG, font=FONT).grid(row=2, column=0, sticky="w", pady=5)
        voice_var = tk.StringVar()
        voice_combo = self._combo(form, [], 40)
        voice_combo.configure(textvariable=voice_var)
        voice_combo.grid(row=2, column=1, sticky="ew", padx=(10, 0), pady=5)
        refresh_btn = ttk.Button(form, text="Обновить", width=12, command=lambda: load_voices())
        refresh_btn.grid(row=2, column=2, padx=(8, 0), pady=5)

        tk.Label(form, text="ID голоса или ссылка", bg=BG, fg=FG, font=FONT).grid(row=3, column=0, sticky="w", pady=5)
        id_entry = ttk.Entry(form, textvariable=id_var, width=46)
        id_entry.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(10, 0), pady=5)
        self._prepare_entry(id_entry)

        status = tk.Label(win, text="", bg=BG, fg=MUTED, font=FONT_SMALL, anchor="w",
                          justify="left", wraplength=595)
        status.pack(fill="x", padx=18)
        tk.Label(win, text="Список берётся из твоего аккаунта Fish Audio (свои голоса) и из библиотеки "
                           "популярных русских голосов. Любой другой голос можно добавить по ID или ссылке "
                           "fish.audio/m/<ID> — он появится в списке «Голос» как «Fish: …». "
                           "Модель s3-pro-free — бесплатный тариф; s3-pro — если есть баланс.",
                 bg=BG, fg=MUTED, font=FONT_SMALL, wraplength=595, justify="left").pack(anchor="w", padx=18)

        def labels_for(voices: list[dict]) -> tuple[list[str], dict[str, str]]:
            mapping: dict[str, str] = {FISH_MAKSIM_TITLE: FISH_MAKSIM_VOICE}
            values = [FISH_MAKSIM_TITLE]
            for voice in voices:
                label = str(voice.get("title") or "Без названия")
                while label in mapping:
                    label += " ·"
                mapping[label] = str(voice["id"])
                values.append(label)
            return values, mapping

        def apply_voices(values: list[str], mapping: dict[str, str]) -> None:
            nonlocal voice_labels
            voice_labels = mapping
            voice_combo.configure(values=values)
            voice_combo.configure(height=min(18, max(6, len(values))))
            current = id_var.get().strip() or FISH_MAKSIM_VOICE
            label = next((l for l, vid in mapping.items() if vid == current), None)
            voice_var.set(label or "Введён вручную")

        def on_voice_selected(_event=None) -> None:
            vid = voice_labels.get(voice_var.get())
            if vid:
                id_var.set(vid)

        voice_combo.bind("<<ComboboxSelected>>", on_voice_selected)
        apply_voices(*labels_for(dialog_voices))
        if saved_voice_id == FISH_MAKSIM_VOICE:
            status.configure(text="Выбран «Бот Максим» — голос Кавы.")

        state = {"busy": False, "voices": None, "error": None}

        def poll() -> None:
            if not win.winfo_exists():
                return
            if state["busy"]:
                win.after(150, poll)
                return
            refresh_btn.state(["!disabled"])
            error = state["error"]
            if error:
                status.configure(text=error)
                return
            voices = state["voices"] or []
            dialog_voices.clear()
            dialog_voices.extend(voices)
            apply_voices(*labels_for(dialog_voices))
            status.configure(
                text=f"Загружено голосов: {len(dialog_voices)} + Бот Максим. Выбери голос из списка."
            )

        def load_voices() -> None:
            if state["busy"]:
                return
            key = key_var.get().strip()
            if not key:
                status.configure(text="Сначала вставь API-ключ Fish Audio (fish.audio/app/api-keys).")
                return
            state.update(busy=True, voices=None, error=None)
            refresh_btn.state(["disabled"])
            status.configure(text="Загружаю список голосов…")

            def worker() -> None:
                try:
                    voices = fish_list_voices(key)
                except TTSError as exc:
                    state["error"] = str(exc)
                except Exception as exc:  # noqa: BLE001
                    state["error"] = f"Не удалось загрузить голоса: {exc}"
                else:
                    state["voices"] = voices
                finally:
                    state["busy"] = False

            threading.Thread(target=worker, daemon=True).start()
            win.after(150, poll)

        def save() -> None:
            raw_id = id_var.get().strip()
            if raw_id.lower().startswith(("http://", "https://")) and "fish.audio" not in raw_id.lower():
                status.configure(text="Нужна ссылка с fish.audio/m/<ID> или ID голоса Fish Audio.")
                return
            voice_id = normalize_fish_voice_id(raw_id) or FISH_MAKSIM_VOICE
            if not all(ch.isalnum() or ch in "-_" for ch in voice_id):
                status.configure(text="Некорректный ID или ссылка. Пример: fish.audio/m/<ID>.")
                return
            self.fish_voices = [dict(v) for v in dialog_voices]
            title = next((str(v.get("title") or "") for v in dialog_voices if str(v["id"]) == voice_id), "")
            if voice_id != FISH_MAKSIM_VOICE and not any(str(v["id"]) == voice_id for v in self.fish_voices):
                previous_id = str(self.cfg.get("fish_voice_id") or "")
                previous_title = str(self.cfg.get("fish_voice_title") or "") if previous_id == voice_id else ""
                title = title or previous_title or f"Голос {voice_id[:8]}"
                self.fish_voices.append({"id": voice_id, "title": title})
            self.cfg["fish_api_key"] = key_var.get().strip()
            self.cfg["fish_model"] = model_var.get().strip() or "s3-pro-free"
            self.cfg["fish_voice_id"] = voice_id
            self.cfg["fish_voice_title"] = (
                FISH_MAKSIM_TITLE if voice_id == FISH_MAKSIM_VOICE else (title or f"Голос {voice_id[:8]}")
            )
            self.cfg["fish_voices"] = [dict(v) for v in self.fish_voices]
            save_config(self.cfg)

            self._refresh_provider_values()
            if voice_id == FISH_MAKSIM_VOICE:
                label = "Бот Максим"
            else:
                label = next((l for l, v in self.fish_label_map.items() if v["id"] == voice_id), "Бот Максим")
            self.provider_var.set(label)
            self._on_provider_changed()
            self._log("good", f"Голос Fish Audio: {self.cfg['fish_voice_title']}. Нажми «Проверить голос».")
            win.destroy()

        buttons = tk.Frame(win, bg=BG)
        buttons.pack(fill="x", padx=18, pady=14)
        ttk.Button(buttons, text="Открыть fish.audio",
                   command=lambda: webbrowser.open("https://fish.audio/app/api-keys/")).pack(side="left")
        ttk.Button(buttons, text="Сохранить", style="Accent.TButton", command=save).pack(side="right")
        ttk.Button(buttons, text="Отмена", command=win.destroy).pack(side="right", padx=8)

    def _show_eleven_dialog(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("ElevenLabs")
        win.configure(bg=BG)
        self._center_dialog(win, 560, 335)
        win.transient(self.root)
        win.grab_set()

        tk.Label(win, text="ElevenLabs (опционально)", bg=BG, fg=FG,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=18, pady=(16, 2))
        tk.Label(win, text="Ключ хранится локально в config.json. Голос звучит живее, но сервис платный.",
                 bg=BG, fg=MUTED, font=FONT_SMALL, wraplength=520, justify="left").pack(anchor="w", padx=18)

        form = tk.Frame(win, bg=BG)
        form.pack(fill="x", padx=18, pady=14)
        form.grid_columnconfigure(1, weight=1)
        key_var = tk.StringVar(value=self.cfg.get("elevenlabs_key", ""))
        voice_var = tk.StringVar(value=self.cfg.get("elevenlabs_voice", "21m00Tcm4TlvDq8ikWAM"))
        model_var = tk.StringVar(value=self.cfg.get("elevenlabs_model", "eleven_multilingual_v2"))

        tk.Label(form, text="API-ключ", bg=BG, fg=FG, font=FONT).grid(row=0, column=0, sticky="w", pady=5)
        show_var = tk.BooleanVar(value=not bool(key_var.get()))
        key_entry = ttk.Entry(form, textvariable=key_var, width=42, show="" if show_var.get() else "•")
        key_entry.grid(row=0, column=1, sticky="ew", padx=(10, 0), pady=5)
        self._prepare_entry(key_entry)
        win.after(150, key_entry.focus_set)

        def toggle_key() -> None:
            key_entry.configure(show="" if show_var.get() else "•")

        ttk.Checkbutton(form, text="Показать", variable=show_var, command=toggle_key).grid(
            row=0, column=2, padx=(8, 0))

        tk.Label(form, text="Voice ID", bg=BG, fg=FG, font=FONT).grid(row=1, column=0, sticky="w", pady=5)
        voice_entry = ttk.Entry(form, textvariable=voice_var, width=42)
        voice_entry.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(10, 0), pady=5)
        self._prepare_entry(voice_entry)
        tk.Label(form, text="Модель", bg=BG, fg=FG, font=FONT).grid(row=2, column=0, sticky="w", pady=5)
        model_entry = ttk.Entry(form, textvariable=model_var, width=42)
        model_entry.grid(row=2, column=1, columnspan=2, sticky="ew", padx=(10, 0), pady=5)
        self._prepare_entry(model_entry)

        tk.Label(win, text="Voice ID можно взять на elevenlabs.io → Voices. Для русского подойдёт model_id "
                           "eleven_multilingual_v2.", bg=BG, fg=MUTED, font=FONT_SMALL,
                 wraplength=510, justify="left").pack(anchor="w", padx=18)

        def save() -> None:
            self.cfg["elevenlabs_key"] = key_var.get().strip()
            self.cfg["elevenlabs_voice"] = voice_var.get().strip() or "21m00Tcm4TlvDq8ikWAM"
            self.cfg["elevenlabs_model"] = model_var.get().strip() or "eleven_multilingual_v2"
            save_config(self.cfg)
            self._log("good", "Настройки ElevenLabs сохранены.")
            self._update_provider_ui()
            win.destroy()

        buttons = tk.Frame(win, bg=BG)
        buttons.pack(fill="x", padx=18, pady=16)
        ttk.Button(buttons, text="Открыть elevenlabs.io",
                   command=lambda: webbrowser.open("https://elevenlabs.io")).pack(side="left")
        ttk.Button(buttons, text="Сохранить", style="Accent.TButton", command=save).pack(side="right")
        ttk.Button(buttons, text="Отмена", command=win.destroy).pack(side="right", padx=8)

    # ---------- закрытие ----------
    def _on_close(self) -> None:
        self._closing = True
        self._cancel.set()
        for callback in (self._pump_call, self._tick_call, self._page_animation):
            if callback is not None:
                self.root.after_cancel(callback)
        if self._save_after_id is not None:
            self.root.after_cancel(self._save_after_id)
            self._save_after_id = None
        try:
            self._read_ui()
            save_config(self.cfg)
        except Exception:
            pass
        try:
            self._hotkey.stop()
        except Exception:
            pass
        try:
            self._stop_realtime(log=False)
        except Exception:
            pass
        try:
            self.player.stop()
        except Exception:
            pass
        try:
            self.recorder.close()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


def _ref(dev: Device | None) -> dict | None:
    if dev is None:
        return None
    return {"name": dev.name, "hostapi": dev.hostapi}


def _stt_check(path: str, engine: str | None = None, model: str | None = None) -> int:
    """Диагностика: распознать WAV выбранным движком и записать результат в stt-check.txt."""
    from config import data_dir

    result_path = data_dir() / "stt-check.txt"
    lines: list[str] = []
    try:
        audio, sr = sf.read(path, dtype="float32", always_2d=False)
        if getattr(audio, "ndim", 1) > 1:
            audio = audio.mean(axis=1)
        cfg = load_config()
        engine = str(engine or cfg.get("stt_engine", "gigaam"))
        if model is None:
            model = str(cfg.get("gigaam_model", "v4-e2e-rnnt") if engine == "gigaam"
                        else cfg.get("whisper_model", "small"))
        else:
            model = str(model)
        stt = SpeechToText(
            log=lambda level, msg: lines.append(f"[{level}] {msg}"),
            progress=lambda percent: lines.append(f"progress={percent}"),
        )
        text = stt.transcribe(
            np.asarray(audio, dtype=np.float32),
            int(sr),
            engine,
            str(cfg.get("stt_lang", "ru-RU")),
            model,
            model,
        )
        lines.append(f"engine={engine} model={model} sr={sr} len={len(audio) / sr:.2f}")
        lines.append(f"text={text}")
        code = 0
    except Exception as exc:  # noqa: BLE001
        lines.append(f"error={exc!r}")
        log_line(traceback.format_exc())
        code = 1
    try:
        result_path.write_text("\n".join(lines), "utf-8")
    except Exception:
        pass
    return code


def main() -> None:
    if len(sys.argv) >= 3 and sys.argv[1] == "--stt-check":
        engine = sys.argv[3] if len(sys.argv) > 3 else None
        model = sys.argv[4] if len(sys.argv) > 4 else None
        raise SystemExit(_stt_check(sys.argv[2], engine, model))
    if sys.platform != "win32":
        print("Приложение рассчитано на Windows.")
        return
    root = tk.Tk()

    def excepthook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        log_line(f"UNCAUGHT: {text}")
        try:
            messagebox.showerror("Robot Voice — ошибка", f"{exc}\n\nПодробности в robotvoice.log")
        except Exception:
            pass

    sys.excepthook = excepthook
    try:
        from ctypes import windll
        windll.shell32.SetCurrentProcessExplicitAppUserModelID("RobotVoice.App")
    except Exception:
        pass
    app = RobotVoiceApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()


