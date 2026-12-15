@echo off
setlocal
cd /d "%~dp0"

if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" goto use_312
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" goto use_311
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" goto use_313
where py >nul 2>nul
if not errorlevel 1 goto use_py
where python >nul 2>nul
if not errorlevel 1 goto use_python
goto missing

:use_312
"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%~dp0install.py"
goto finish

:use_311
"%LOCALAPPDATA%\Programs\Python\Python311\python.exe" "%~dp0install.py"
goto finish

:use_313
"%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%~dp0install.py"
goto finish

:use_py
py -3 "%~dp0install.py"
goto finish

:use_python
python "%~dp0install.py"
goto finish

:missing
echo.
echo Python was not found.
echo Install 64-bit Python 3.12 from https://www.python.org/downloads/windows/
echo Check "Add python.exe to PATH" in the installer, then run install.bat again.
echo.
pause
exit /b 1

:finish
if errorlevel 1 goto fail
echo.
echo ============================================
echo  Done! Now run run.bat
echo ============================================
echo.
pause
exit /b 0

:fail
echo.
echo Installation failed. Read the message above, fix the problem and run install.bat again.
echo.
pause
exit /b 1
