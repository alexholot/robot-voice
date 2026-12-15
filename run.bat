@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto setup
".venv\Scripts\python.exe" -c "import numpy, sounddevice, soundfile, piper_tts" >nul 2>nul
if errorlevel 1 goto setup
if not exist ".venv\Scripts\pythonw.exe" goto setup
goto launch

:setup
echo First launch: preparing Robot Voice...
echo This can take a few minutes on the first run.
call "%~dp0install.bat" --from-run
if errorlevel 1 exit /b 1
if not exist ".venv\Scripts\pythonw.exe" goto setup_failed
".venv\Scripts\python.exe" -c "import numpy, sounddevice, soundfile, piper_tts" >nul 2>nul
if errorlevel 1 goto setup_failed

:launch
start "" ".venv\Scripts\pythonw.exe" "%~dp0app.py"
exit /b 0

:setup_failed
echo Robot Voice is not ready. Run install.bat and read the error message.
pause
exit /b 1
