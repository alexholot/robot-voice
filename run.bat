@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto missing
if not exist ".venv\Scripts\pythonw.exe" goto missing
".venv\Scripts\python.exe" -c "import numpy, sounddevice, soundfile, piper_tts" >nul 2>nul
if errorlevel 1 goto broken
start "" ".venv\Scripts\pythonw.exe" "%~dp0app.py"
exit /b 0

:missing
echo Dependencies are not installed. Run install.bat first.
pause
exit /b 1

:broken
echo Dependencies are missing or broken. Run install.bat and wait until it finishes.
echo If it fails, read the message in that window.
pause
exit /b 1
