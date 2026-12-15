@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PY_VERSION=3.12.10"
set "PY_URL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
set "PY_SHA256=67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb"
set "PY_DIR=%LOCALAPPDATA%\Programs\RobotVoice\Python312"
set "PY_EXE=%PY_DIR%\python.exe"
set "PY_INSTALLER=%TEMP%\RobotVoice-python-%PY_VERSION%-amd64.exe"
set "NOPAUSE=0"
if /i "%~1"=="--from-run" set "NOPAUSE=1"
set "RC=1"

rem Use an existing compatible Python when it is already available.
if exist "%PY_EXE%" goto try_bootstrap
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" goto try_312
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" goto try_311
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" goto try_313
where py >nul 2>nul
if not errorlevel 1 goto try_py
where python >nul 2>nul
if not errorlevel 1 goto try_python
goto install_python

:try_bootstrap
"%PY_EXE%" -c "import sys" >nul 2>nul
if errorlevel 1 goto install_python
"%PY_EXE%" "%~dp0install.py"
set "RC=%ERRORLEVEL%"
goto after_python

:try_312
"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%~dp0install.py"
set "RC=%ERRORLEVEL%"
goto after_python

:try_311
"%LOCALAPPDATA%\Programs\Python\Python311\python.exe" "%~dp0install.py"
set "RC=%ERRORLEVEL%"
goto after_python

:try_313
"%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%~dp0install.py"
set "RC=%ERRORLEVEL%"
goto after_python

:try_py
py -3 -c "import sys" >nul 2>nul
if errorlevel 1 goto try_python_fallback
py -3 "%~dp0install.py"
set "RC=%ERRORLEVEL%"
goto after_python

:try_python_fallback
where python >nul 2>nul
if not errorlevel 1 goto try_python
goto install_python

:try_python
python -c "import sys" >nul 2>nul
if errorlevel 1 goto install_python
python "%~dp0install.py"
set "RC=%ERRORLEVEL%"
goto after_python

:after_python
if "%RC%"=="0" goto success
if "%RC%"=="42" goto install_python
echo.
echo Dependency installation failed.
goto fail

:install_python
echo.
echo Compatible Python was not found.
echo Downloading official 64-bit Python %PY_VERSION% from python.org...

if exist "%PY_INSTALLER%" (
    certutil -hashfile "%PY_INSTALLER%" SHA256 2>nul | findstr /i /c:"%PY_SHA256%" >nul
    if not errorlevel 1 goto run_python_installer
    del /f /q "%PY_INSTALLER%" >nul 2>nul
)

where curl.exe >nul 2>nul
if errorlevel 1 goto download_with_powershell
echo Downloading Python installer...
curl.exe --location --fail --silent --show-error --output "%PY_INSTALLER%" "%PY_URL%"
if errorlevel 1 goto download_failed
goto verify_download

:download_with_powershell
echo Downloading Python installer with PowerShell...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -UseBasicParsing -Uri '%PY_URL%' -OutFile '%PY_INSTALLER%' -ErrorAction Stop; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
if errorlevel 1 goto download_failed

:verify_download
certutil -hashfile "%PY_INSTALLER%" SHA256 2>nul | findstr /i /c:"%PY_SHA256%" >nul
if errorlevel 1 goto hash_failed

:run_python_installer
echo Installing Python %PY_VERSION% for the current user. This can take a minute...
echo Target folder: %PY_DIR%
start "" /wait "%PY_INSTALLER%" /quiet InstallAllUsers=0 TargetDir="%PY_DIR%" PrependPath=0 Include_pip=1 Include_tcltk=1 Include_test=0 Include_doc=0 Include_launcher=0 Shortcuts=0 AssociateFiles=0 /log "%TEMP%\RobotVoice-python-install.log"
if not exist "%PY_EXE%" goto python_install_failed
del /f /q "%PY_INSTALLER%" >nul 2>nul
echo Python installed. Installing Robot Voice dependencies...
"%PY_EXE%" "%~dp0install.py"
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" goto success
goto fail

:success
echo.
echo ============================================
echo  Done! Dependencies are installed. Now run run.bat
echo ============================================
echo.
if "%NOPAUSE%"=="0" pause
exit /b 0

:download_failed
echo.
echo Could not download Python from python.org.
echo Check the internet connection and run install.bat again.
goto fail

:hash_failed
echo.
echo The downloaded Python installer failed the integrity check.
echo Delete "%PY_INSTALLER%" and run install.bat again.
goto fail

:python_install_failed
echo.
echo Python was downloaded, but the installer did not finish.
echo Try running install.bat again. If it still fails, install 64-bit Python 3.12 manually:
echo https://www.python.org/downloads/windows/
echo Installer log: %TEMP%\RobotVoice-python-install.log
goto fail

:fail
echo.
echo Installation failed. Read the message above and run install.bat again.
echo.
pause
exit /b 1
