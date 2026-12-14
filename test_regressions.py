"""Проверки отмены озвучки, пауз real-time, локальных голосов и темпа."""
from __future__ import annotations

import json
import queue
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

import app
import audio_engine as ae
import config
import stt
import tts
from realtime import RealtimeListener
from studio_ui import audio_envelope


class RegressionTests(unittest.TestCase):
    def test_studio_keeps_errors_and_matching_result_after_failed_synthesis(self):
        root = tk.Tk()
        settings = {**config.DEFAULTS, "fish_voices": [], "stt_engine": "google", "mode": "toggle"}
        with patch("app.load_config", return_value=settings), patch("app.save_config"), \
                patch.object(app.RobotVoiceApp, "_open_initial_mic"), \
                patch.object(app.RobotVoiceApp, "_start_hotkey"), \
                patch.object(app.RobotVoiceApp, "_warm_stt"):
            voice = app.RobotVoiceApp(root)
            try:
                root.geometry("360x650")
                root.update()
                first = voice._new_job()
                samples = np.ones(1000, dtype=np.float32)
                voice._post_for(first, "last_audio", samples, 16000, audio_envelope(samples), "Первая фраза")
                voice._post_for(first, "finished")
                root.after_cancel(voice._pump_call)
                voice._pump()
                voice._new_job()
                voice._log("error", "Нет соединения")
                voice._post_for(voice._job, "finished")
                voice._post_for(first, "last_audio", samples, 16000, audio_envelope(samples), "Устаревшая фраза")
                root.after_cancel(voice._pump_call)
                voice._pump()
                self.assertEqual(voice._orb_state, "error")
                self.assertEqual(voice._result_error.cget("text"), "Нет соединения")
                self.assertEqual(voice.last_phrase.cget("text"), "Первая фраза")
                self.assertIs(voice._last_audio[0], samples)
                voice._stop_everything()
                self.assertEqual(voice._orb_state, "ready")
                self.assertEqual(voice._result_error.cget("text"), "")
                self.assertTrue(voice._studio_compact)
                self.assertTrue(voice._tiles_narrow)
                voice._show_page("settings", animate=False)
                root.update()
                self.assertLessEqual(voice._pages["settings"].winfo_width(), voice._viewport.winfo_width())
            finally:
                voice._on_close()

    def test_result_preview_never_routes_to_virtual_cable(self):
        def device(index, name):
            return SimpleNamespace(index=index, name=name, max_output=2)

        voice = app.RobotVoiceApp.__new__(app.RobotVoiceApp)
        voice.q = queue.Queue()
        voice.output_dev = voice.monitor_dev = device(1, "Speakers (Steam Streaming Microphone)")
        headphones = device(2, "Headphones")
        voice.devices = [voice.output_dev, headphones]
        voice.player = Mock()
        voice.player.play.return_value = []
        audio = np.ones(1000, dtype=np.float32)
        cfg = {"_cancel": threading.Event(), "monitor_enabled": True}
        with patch.object(app.ae, "preferred_monitor", return_value=headphones):
            voice._play_job(audio, 16000, cfg, 1, started=0, timing="Test", local=True)
        self.assertEqual(voice.player.play.call_args.args[2], [(2, .9)])
        voice._play_job(audio, 16000, cfg, 1, started=0, timing="Test", phrase="Проверка")
        event = voice.q.get_nowait()[2]
        self.assertEqual(event[0], "last_audio")
        self.assertEqual(event[3:], (audio_envelope(audio), "Проверка"))
        self.assertEqual([target[0] for target in voice.player.play.call_args.args[2]], [1])

    def test_tempo_preserves_pitch_and_duration(self):
        sr = 22050
        audio = np.sin(2 * np.pi * 440 * np.arange(sr * 3) / sr).astype("float32")
        for rate in (0.8, 1.2, 1.5):
            adjusted = ae.change_tempo(audio, sr, rate)
            self.assertAlmostEqual(len(adjusted) / sr, 3 / rate, delta=0.04)
            peak_hz = np.argmax(abs(np.fft.rfft(adjusted))) * sr / len(adjusted)
            self.assertAlmostEqual(peak_hz, 440, delta=2)
        np.testing.assert_array_equal(audio, ae.change_tempo(audio, sr, 1))
        self.assertTrue(len(ae.change_tempo(audio[:200], sr, 1.5)))

    def test_settings_recover_from_invalid_values(self):
        with tempfile.TemporaryDirectory() as folder, patch("config.data_dir", return_value=Path(folder)):
            (Path(folder) / "config.json").write_text(json.dumps({
                "volume": None, "speech_rate": "nan", "realtime_silence_ms": -5,
                "fish_voices": "broken", "input_device": [], "mode": None,
            }), "utf-8")
            settings = config.load_config()
            self.assertEqual(settings["speech_rate"], 1)
            self.assertEqual(settings["volume"], 100)
            self.assertEqual(settings["realtime_silence_ms"], 250)
            self.assertEqual(settings["fish_voices"], [])
            self.assertIsNone(settings["input_device"])
            self.assertEqual(settings["mode"], "hold")

    def test_cancelled_play_cannot_stop_new_play(self):
        player = ae.Player()
        cancel = threading.Event()
        cancel.set()
        current_stop = player._stop
        with patch("audio_engine.sd.OutputStream") as output:
            self.assertEqual(player.play(np.ones(100), 16000, [(0, 1)], cancel=cancel), [])
            output.assert_not_called()
        self.assertIs(player._stop, current_stop)
        self.assertFalse(current_stop.is_set())

    def test_playing_flag_belongs_to_latest_play(self):
        player = ae.Player()
        first_entered = threading.Event()
        first_release = threading.Event()
        second_entered = threading.Event()
        second_release = threading.Event()

        def play_impl(audio, *args):
            if audio[0] == 1:
                first_entered.set()
                first_release.wait(2)
            else:
                second_entered.set()
                second_release.wait(2)
            return []

        with patch.object(player, "_play", side_effect=play_impl):
            first = threading.Thread(target=player.play, args=(np.ones(10), 16000, []))
            second = threading.Thread(target=player.play, args=(np.ones(10) * 2, 16000, []))
            first.start()
            self.assertTrue(first_entered.wait(2))
            second.start()
            first_release.set()
            self.assertTrue(second_entered.wait(2))
            first.join(2)
            self.assertTrue(player.playing)
            second_release.set()
            second.join(2)
            self.assertFalse(player.playing)

    def test_old_job_cannot_resume_new_listener(self):
        voice_app = app.RobotVoiceApp.__new__(app.RobotVoiceApp)
        voice_app._job = 1
        voice_app._cancel = threading.Event()
        voice_app._listen_lock = threading.RLock()
        voice_app._listen_pauses = {}
        voice_app._realtime = SimpleNamespace(running=True, pause=Mock(), resume=Mock())
        voice_app.q = queue.Queue()
        voice_app.player = Mock()
        voice_app._pause_listening(1)
        old_cancel = voice_app._cancel
        self.assertEqual(voice_app._new_job(), 2)
        self.assertTrue(old_cancel.is_set())
        voice_app._resume_listening(1)
        voice_app._realtime.resume.assert_not_called()
        voice_app._resume_listening(2)
        voice_app._realtime.resume.assert_called_once()

    def test_preview_uses_voice_language(self):
        voice_app = app.RobotVoiceApp.__new__(app.RobotVoiceApp)
        voice_app._speak_async = Mock()
        voice_app._preview_local_voice("en_US-ryan-high")
        args = voice_app._speak_async.call_args.kwargs["overrides"]
        self.assertEqual(args["tts_lang"], "en")
        self.assertEqual(args["piper_custom_voice"], "en_US-ryan-high")

    def test_piper_does_not_send_text_online_on_language_mismatch(self):
        cfg = {"tts_provider": "piper_custom", "piper_custom_voice": "en_US-ryan-high", "tts_lang": "ru"}
        with patch("tts.piper_downloaded", return_value=True), patch("tts.google_tts") as google:
            with self.assertRaises(tts.TTSError):
                tts.TextToSpeech().synth("hello", cfg)
            google.assert_not_called()

    def test_piper_rejects_paths_outside_catalog(self):
        with self.assertRaises(tts.TTSError):
            tts.piper_voice_paths("../../outside-medium")

    def test_piper_rejects_corrupt_settings(self):
        with tempfile.TemporaryDirectory() as folder, patch("tts._piper_dir", return_value=Path(folder)):
            model, settings, _ = tts.piper_voice_paths("denis")
            with model.open("wb") as file:
                file.truncate(11_000_000)
            settings.write_text("x" * 1200, "utf-8")
            self.assertFalse(tts.piper_downloaded("denis"))
            settings.write_text(json.dumps({"audio": {"sample_rate": 22050}, "padding": "x" * 1200}), "utf-8")
            self.assertTrue(tts.piper_downloaded("denis"))

    def test_incomplete_download_keeps_previous_file(self):
        response = Mock()
        response.headers = {"content-length": "100"}
        response.iter_content.return_value = [b"partial"]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with tempfile.TemporaryDirectory() as folder, patch("tts.requests.get", return_value=response):
            destination = Path(folder) / "voice.onnx"
            destination.write_bytes(b"previous")
            with self.assertRaises(tts.TTSError):
                tts._download("https://example.com/voice", destination, "test", None)
            self.assertEqual(destination.read_bytes(), b"previous")
            self.assertFalse(destination.with_suffix(".onnx.part").exists())

    def test_gigaam_requires_decoder_joint_vocab_and_config(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            with (path / "v4_encoder.int8.onnx").open("wb") as file:
                file.truncate(246_558_713)
            self.assertFalse(stt._gigaam_complete(path))
            for name, size in (("v4_decoder.int8.onnx", 2_000_000), ("v4_joint.int8.onnx", 600_000),
                               ("v4_vocab.txt", 9000), ("config.json", 170)):
                with (path / name).open("wb") as file:
                    file.truncate(size)
            self.assertTrue(stt._gigaam_complete(path))

    def test_cancelled_stt_and_invalid_audio(self):
        engine = stt.SpeechToText(Mock(), Mock())
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(engine.transcribe(np.ones(16000), 16000, "google", "ru", cancel=cancel), "")
        self.assertEqual(engine.transcribe(np.array([]), 16000, "google", "ru"), "")
        with self.assertRaises(stt.STTError):
            engine.transcribe(np.array([np.nan]), 16000, "google", "ru")

    def test_fish_voice_id_accepts_links(self):
        expected = "0a438fbf645d4b84b83f763fd8617dc6"
        for raw in (
            expected,
            f"https://fish.audio/m/{expected}/",
            f"https://fish.audio/ru/m/{expected}?from=share",
            f"fish.audio/m/{expected}",
        ):
            self.assertEqual(tts.normalize_fish_voice_id(raw), expected)

    def test_piper_url_pair_derives_config(self):
        model, cfg = tts.validate_piper_urls(
            "https://huggingface.co/u/r/resolve/main/voice.onnx?download=true"
        )
        self.assertEqual(model, "https://huggingface.co/u/r/resolve/main/voice.onnx?download=true")
        self.assertEqual(cfg, "https://huggingface.co/u/r/resolve/main/voice.onnx.json?download=true")
        model, cfg = tts.validate_piper_urls(
            "https://example.com/voice.onnx", "https://example.com/other.json"
        )
        self.assertEqual(cfg, "https://example.com/other.json")
        with self.assertRaises(tts.TTSError):
            tts.validate_piper_urls("ftp://example.com/voice.onnx")
        with self.assertRaises(tts.TTSError):
            tts.validate_piper_urls("https://example.com/voice.zip")

    def test_piper_download_url_calls_downloader_and_import(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch("tts._piper_dir", return_value=Path(folder)), \
                patch("tts._download") as download, \
                patch("tts.piper_import_model", return_value="custom_test_123456") as import_model:
            result = tts.piper_download_url(
                "https://example.com/MyVoice.onnx", title="Мой голос"
            )
            self.assertEqual(result, "custom_test_123456")
            self.assertEqual(download.call_args_list[0].args[0], "https://example.com/MyVoice.onnx")
            self.assertEqual(download.call_args_list[1].args[0], "https://example.com/MyVoice.onnx.json")
            self.assertEqual(import_model.call_args.kwargs["title"], "Мой голос")

    def test_custom_piper_model_import_synth_and_delete(self):
        src_onnx, src_cfg, _base = tts.piper_voice_paths("ru_RU-denis-medium")
        if not src_onnx.exists():
            self.skipTest("Нет скачанной модели Piper для проверки импорта")
        with tempfile.TemporaryDirectory() as folder, patch("tts._piper_dir", return_value=Path(folder)):
            tts._piper_cache.clear()
            try:
                vid = tts.piper_import_model(src_onnx, src_cfg, title="Мой голос")
                self.assertTrue(vid.startswith("custom_"))
                self.assertTrue(tts.piper_is_custom(vid))
                self.assertIn(vid, tts.piper_downloaded_voices())
                title, lang, _gender, size = tts.piper_voice_info(vid)
                self.assertEqual((title, lang), ("Мой голос", "ru"))
                self.assertGreaterEqual(size, 10)
                audio, sr = tts.piper_synth("Привет, это проверка своей модели.", vid)
                self.assertGreater(len(audio), sr)
                cfg = {"tts_provider": "piper_custom", "piper_custom_voice": vid, "tts_lang": "ru"}
                audio2, _sr = tts.TextToSpeech().synth("Привет", cfg)
                self.assertGreater(len(audio2), 1000)
                tts.piper_delete(vid)
                self.assertFalse(tts.piper_is_custom(vid))
                self.assertFalse(tts.piper_downloaded(vid))
                self.assertEqual(list(Path(folder).glob(f"{vid}*")), [])
            finally:
                tts._piper_cache.clear()

    def test_custom_model_rejects_invalid_config_and_broken_onnx(self):
        with tempfile.TemporaryDirectory() as folder, patch("tts._piper_dir", return_value=Path(folder)):
            src = Path(folder) / "src"
            src.mkdir()
            onnx = src / "voice.onnx"
            with onnx.open("wb") as file:
                file.truncate(1_500_000)
            cfg = src / "voice.onnx.json"
            cfg.write_text("{not json", "utf-8")
            with self.assertRaises(tts.TTSError):
                tts.piper_import_model(onnx, cfg, title="Плохой")
            cfg.write_text(json.dumps({"audio": {"sample_rate": 22050}}), "utf-8")
            with self.assertRaises(tts.TTSError):
                tts.piper_import_model(onnx, cfg, title="Битый")
            self.assertEqual(tts.load_custom_voices(), {})
            self.assertEqual([p.name for p in Path(folder).glob("custom_*")], [])

    def test_text_overlay_sends_typed_text(self):
        root = tk.Tk()
        root.withdraw()
        voice = app.RobotVoiceApp.__new__(app.RobotVoiceApp)
        voice.root = root
        voice.provider_var = SimpleNamespace(get=lambda: "Бот Максим")
        voice._text_win = None
        voice._text_input = None
        voice._text_status_label = None
        voice._speak_async = Mock()
        voice._center_dialog = lambda win, w, h: win.geometry(f"{w}x{h}")
        try:
            voice._show_text_input()
            root.update()
            widget = voice._text_input
            self.assertIsNotNone(widget)
            widget.insert("1.0", "Привет из текстового окна")
            button = None
            stack = [voice._text_win]
            while stack:
                parent = stack.pop()
                for child in parent.winfo_children():
                    stack.append(child)
                    if isinstance(child, app.ttk.Button) and child.cget("text") == "Озвучить":
                        button = child
            self.assertIsNotNone(button)
            button.invoke()
            voice._speak_async.assert_called_once_with(
                "Привет из текстового окна", cache=True, prefix="Текст"
            )
            self.assertIn("Озвучиваю", voice._text_status_label.cget("text"))
            # пустой текст не отправляется
            voice._speak_async.reset_mock()
            widget.delete("1.0", "end")
            button.invoke()
            voice._speak_async.assert_not_called()
        finally:
            if voice._text_win is not None and voice._text_win.winfo_exists():
                voice._text_win.destroy()
            root.destroy()

    def test_vad_silence_segmentation_and_pause(self):
        result = []
        recorder = SimpleNamespace(frame_sink=None)
        listener = RealtimeListener(recorder, lambda audio, sr: result.append((audio, sr)))
        quiet = np.zeros(320, dtype="float32")
        speech = (np.sin(np.arange(320) * 0.1) * 0.1).astype("float32")
        for _ in range(100):
            listener._process(quiet, 16000)
        self.assertEqual(result, [])
        for _ in range(50):
            listener._process(speech, 16000)
        for _ in range(35):
            listener._process(quiet, 16000)
        self.assertEqual(len(result), 1)
        self.assertGreater(len(result[0][0]), 16000)
        listener.pause()
        listener._push(speech, 16000)
        self.assertTrue(listener._frames.empty())
        listener.resume()
        self.assertFalse(listener._speaking)


if __name__ == "__main__":
    unittest.main()
