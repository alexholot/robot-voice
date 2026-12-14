@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run install.bat first.
    pause
    exit /b 1
)
echo Installing PyInstaller...
".venv\Scripts\python.exe" -m pip install pyinstaller
echo Building RobotVoice.exe...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed --name RobotVoice --collect-all sounddevice --collect-all soundfile --collect-all gtts --collect-all speech_recognition --collect-all vosk --collect-all piper_tts --collect-all onnxruntime --collect-all onnx_asr --collect-all faster_whisper --collect-all ctranslate2 --collect-all tokenizers --collect-all huggingface_hub --collect-all av app.py
if errorlevel 1 goto fail
echo.
echo ============================================
echo  Ready: dist\RobotVoice.exe
echo ============================================
pause
exit /b 0

:fail
echo.
echo Build failed.
pause
exit /b 1
