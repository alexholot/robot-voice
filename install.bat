@echo off
setlocal
cd /d "%~dp0"

set "PYEXE="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PYEXE if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PYEXE if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PYEXE (
    where py >nul 2>nul
    if not errorlevel 1 set "PYEXE=py -3"
)
if not defined PYEXE (
    where python >nul 2>nul
    if not errorlevel 1 set "PYEXE=python"
)

if not defined PYEXE (
    echo.
    echo Python 3.10+ was not found.
    echo Install it from https://www.python.org/downloads/ and run this file again.
    echo.
    pause
    exit /b 1
)

echo Using: %PYEXE%
if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    %PYEXE% -m venv .venv
    if errorlevel 1 goto fail
)

echo Installing dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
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
echo Installation failed. Check your internet connection and try again.
echo.
pause
exit /b 1
