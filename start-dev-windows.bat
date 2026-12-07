@echo off
rem Merdiban on ONE Windows PC for development / demo (debug mode, SQLite, no PostgreSQL needed).
rem Double-click it. Starts Master :8000 + counter T5 :8100 + sync worker, each in its own
rem minimised window, and opens the billing screen. Press a key in THIS window to stop everything.
rem   Master (Accounts)  http://127.0.0.1:8000   admin  / admin123
rem   Counter T5         http://127.0.0.1:8100   biller / biller123
rem Data and logs: var\dev\ (master.log, counter.log, sync.log).
rem
rem Nothing to install first: if the PC has no Python 3.10+, the first run downloads a private
rem Python 3.12 into .win-python\ (internet needed once, a few minutes) and builds .venv.
rem
rem Options (from a Command Prompt in this folder):
rem   start-dev-windows.bat --reset         wipe var\dev, fresh demo data
rem   start-dev-windows.bat --dummy         wipe var\dev, demo data + ~6 weeks of dummy business
rem   start-dev-windows.bat --flush         wipe var\dev, start EMPTY (only admin / admin123)
rem   start-dev-windows.bat --stop-master   (second window) stop only the Master: counter goes offline
rem   start-dev-windows.bat --master-only   (second window) start the Master again: bills sync
rem   start-dev-windows.bat --reload        restart servers on code changes (uses more CPU)
rem   start-dev-windows.bat --no-browser    don't open the browser
rem For the shop's real machines use start-master.bat / start-counter.bat instead (see README.md).
setlocal EnableExtensions
cd /d "%~dp0"
set "ROOT=%CD%"
set "VPY=%ROOT%\.venv\Scripts\python.exe"
set "DEV=%ROOT%\var\dev"
if not defined MASTER_PORT set "MASTER_PORT=8000"
if not defined COUNTER_PORT set "COUNTER_PORT=8100"
if not defined DEV_TERMINAL set "DEV_TERMINAL=T5"
rem T5 -> t5secret (same default as shell/start-dev.sh)
if not defined DEV_TERMINAL_SECRET set "DEV_TERMINAL_SECRET=%DEV_TERMINAL:T=t%secret"
if not defined DEV_SYNC_INTERVAL set "DEV_SYNC_INTERVAL=5"
set "MERDIBAN_DEBUG=1"
set "PYTHONUNBUFFERED=1"
set "PYTHONUTF8=1"
set "MERDIBAN_DB="
set "MERDIBAN_SECRET_KEY="
title Merdiban (dev)

rem ---------------------------------------------------------------- options
set "MODE=all"
set "WIPE=0"
set "DUMMY=0"
set "FLUSH=0"
set "NORELOAD=--noreload"
set "BROWSER=1"
:args
if "%~1"=="" goto :argsdone
set "KNOWN=0"
if /i "%~1"=="--stop-master" goto :stopmaster
if /i "%~1"=="--reset" set "KNOWN=1"
if /i "%~1"=="--reset" set "WIPE=1"
if /i "%~1"=="--dummy" set "KNOWN=1"
if /i "%~1"=="--dummy" set "WIPE=1"
if /i "%~1"=="--dummy" set "DUMMY=1"
if /i "%~1"=="--flush" set "KNOWN=1"
if /i "%~1"=="--flush" set "WIPE=1"
if /i "%~1"=="--flush" set "FLUSH=1"
if /i "%~1"=="--master-only" set "KNOWN=1"
if /i "%~1"=="--master-only" set "MODE=master"
if /i "%~1"=="--reload" set "KNOWN=1"
if /i "%~1"=="--reload" set "NORELOAD="
if /i "%~1"=="--no-browser" set "KNOWN=1"
if /i "%~1"=="--no-browser" set "BROWSER=0"
shift
if "%KNOWN%"=="1" goto :args
echo Unknown option: %0
echo Usage: start-dev-windows.bat [--reset ^| --dummy ^| --flush ^| --master-only ^| --stop-master] [--reload] [--no-browser]
goto :fail
:argsdone

rem ---------------------------------------------------------------- .venv ready? then skip setup
"%VPY%" -c "import django, waitress, whitenoise, rest_framework, requests" >nul 2>nul
if not errorlevel 1 goto :ready

rem ---------------------------------------------------------------- find Python 3.10+ to build .venv
set "BOOT="
set "LOCAL_PY=%ROOT%\.win-python\python\python.exe"
set "PYCHECK=import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if defined DEV_PYTHON set "BOOT=%DEV_PYTHON%"
if defined BOOT goto :havepy
"%LOCAL_PY%" -c "%PYCHECK%" >nul 2>nul && set "BOOT=%LOCAL_PY%"
if defined BOOT goto :havepy
for %%V in (3.13 3.12 3.11 3.10) do if not defined BOOT py -%%V -c "%PYCHECK%" >nul 2>nul && set "BOOT=py -%%V"
if defined BOOT goto :havepy
python -c "%PYCHECK%" >nul 2>nul && set "BOOT=python"
if defined BOOT goto :havepy

rem ---------------------------------------------------------------- none: download a private Python
rem Into .win-python\ only (~30 MB): no admin rights, nothing installed system-wide.
rem Checked against a fixed SHA-256 before use. curl.exe and tar.exe come with Windows 10 / 11.
set "PBS_TAG=20261110"
set "ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "ARCH=%PROCESSOR_ARCHITEW6432%"
set "PBS_ARCH="
if /i "%ARCH%"=="AMD64" set "PBS_ARCH=x86_64"
if /i "%ARCH%"=="AMD64" set "PBS_SHA=e23fe5b16926de1d81661b1a97352e89fb167549c55a6825796ccd0f32ec7f1b"
if /i "%ARCH%"=="ARM64" set "PBS_ARCH=aarch64"
if /i "%ARCH%"=="ARM64" set "PBS_SHA=7122bf62a0cf601527ba62e19ca715d64db86b269765da23937e9ac7f968f39c"
if not defined PBS_ARCH (
    echo This Windows is %ARCH% ^(32-bit^). Use 64-bit Windows, or install Python 3.10+ from python.org.
    goto :fail
)
set "PBS_FILE=cpython-3.12.16+%PBS_TAG%-%PBS_ARCH%-pc-windows-msvc-install_only.tar.gz"
where curl.exe >nul 2>nul || goto :nocurl
where tar.exe >nul 2>nul || goto :nocurl
echo Python 3.10+ not found - downloading a private Python 3.12 for Merdiban (first run only)...
if exist "%ROOT%\.win-python" rmdir /s /q "%ROOT%\.win-python"
mkdir "%ROOT%\.win-python"
set "TGZ=%ROOT%\.win-python\python.tar.gz"
curl.exe -fL --retry 3 --progress-bar -o "%TGZ%" "https://github.com/astral-sh/python-build-standalone/releases/download/%PBS_TAG%/%PBS_FILE%"
if errorlevel 1 (
    echo Download failed - check the internet connection and run this again.
    goto :fail
)
set "GOT="
for /f "skip=1 delims=" %%H in ('certutil -hashfile "%TGZ%" SHA256') do if not defined GOT set "GOT=%%H"
if not defined GOT set "GOT=none"
set "GOT=%GOT: =%"
if /i not "%GOT%"=="%PBS_SHA%" (
    echo Downloaded Python is damaged ^(checksum mismatch^) - run this again.
    rmdir /s /q "%ROOT%\.win-python"
    goto :fail
)
tar.exe -xzf "%TGZ%" -C "%ROOT%\.win-python"
if errorlevel 1 goto :fail
del "%TGZ%"
set "BOOT=%LOCAL_PY%"

:havepy
rem ---------------------------------------------------------------- build .venv (first run only)
rem Also rebuilds a .venv copied from Linux / Mac (it has no Scripts\python.exe).
echo Creating Python environment (first run only, takes a few minutes)...
if "%BOOT%"=="%LOCAL_PY%" goto :venvlocal
%BOOT% -m venv --clear "%ROOT%\.venv"
goto :venvmade
:venvlocal
"%LOCAL_PY%" -m venv --clear "%ROOT%\.venv"
:venvmade
if not exist "%VPY%" goto :novenv
"%VPY%" -m pip install -q --upgrade pip
"%VPY%" -m pip install -q -r "%ROOT%\requirements.txt"
if not errorlevel 1 goto :ready
rem psycopg (PostgreSQL) may have no wheel for this PC; dev mode uses SQLite and doesn't need it.
echo Install failed - retrying without psycopg (not needed in dev, which uses SQLite)...
findstr /v /b "psycopg" "%ROOT%\requirements.txt" > "%ROOT%\.venv\requirements-nopg.txt"
"%VPY%" -m pip install -q -r "%ROOT%\.venv\requirements-nopg.txt"
if errorlevel 1 goto :fail

:ready
rem ---------------------------------------------------------------- stop leftovers, wipe if asked
if "%MODE%"=="all" call :killall
if "%MODE%"=="master" call :killmaster
if "%WIPE%"=="0" goto :nowipe
echo Wiping %DEV%
if exist "%DEV%" rmdir /s /q "%DEV%"
if exist "%DEV%" (
    echo Could not wipe %DEV% - is Merdiban still open somewhere? Close it and try again.
    goto :fail
)
:nowipe
if not exist "%DEV%\master" mkdir "%DEV%\master"
if not exist "%DEV%\counter-%DEV_TERMINAL%" mkdir "%DEV%\counter-%DEV_TERMINAL%"
if not defined NORELOAD echo Auto-reload on: servers restart on code changes.
if defined NORELOAD echo Light mode: no auto-reload - restart after code changes (or use --reload).

rem ---------------------------------------------------------------- Master
call :usemaster
echo Master: preparing database...
"%VPY%" manage.py migrate --noinput -v 0
if errorlevel 1 goto :fail
if "%FLUSH%"=="0" goto :noflush
"%VPY%" manage.py shell -v 0 -c "from django.contrib.auth import get_user_model; get_user_model().objects.create_superuser('admin', '', 'admin123', first_name='Admin')"
if errorlevel 1 goto :fail
type nul > "%DEV%\master\.empty"
echo Empty database ready. Login: admin / admin123
:noflush
if exist "%DEV%\master\.seeded" goto :seeded
if exist "%DEV%\master\.empty" goto :seeded
"%VPY%" manage.py seed_demo
if errorlevel 1 goto :fail
type nul > "%DEV%\master\.seeded"
:seeded
if "%DUMMY%"=="0" goto :nodummy
echo Creating dummy data (about 20 seconds)...
"%VPY%" manage.py seed_dummy
if errorlevel 1 goto :fail
:nodummy
start "Merdiban dev MASTER" /min cmd /c ""%VPY%" manage.py runserver %NORELOAD% 127.0.0.1:%MASTER_PORT% >> "%DEV%\master.log" 2>&1"
call :waitfor "http://127.0.0.1:%MASTER_PORT%/login/" master.log
if errorlevel 1 goto :fail
if "%MODE%"=="master" goto :masteronly

rem The counter can only start once the Master knows it (empty start, or counter not set up yet).
"%VPY%" manage.py shell -v 0 -c "import sys; from masters.models import Terminal; t = Terminal.objects.filter(code='%DEV_TERMINAL%').first(); sys.exit(0 if t and t.secret_hash and t.check_secret('%DEV_TERMINAL_SECRET%') and t.companies.exists() else 1)" >nul 2>nul
if errorlevel 1 goto :nocounter

rem ---------------------------------------------------------------- Counter
call :usecounter
echo Counter %DEV_TERMINAL%: preparing database...
"%VPY%" manage.py migrate --noinput -v 0
if errorlevel 1 goto :stopfail
"%VPY%" manage.py biller_setup --if-needed --master "http://127.0.0.1:%MASTER_PORT%" --terminal "%DEV_TERMINAL%" --secret "%DEV_TERMINAL_SECRET%"
if errorlevel 1 goto :stopfail
start "Merdiban dev COUNTER" /min cmd /c ""%VPY%" manage.py runserver %NORELOAD% 127.0.0.1:%COUNTER_PORT% >> "%DEV%\counter.log" 2>&1"
start "Merdiban dev SYNC" /min cmd /c ""%VPY%" manage.py sync_worker %NORELOAD% --interval %DEV_SYNC_INTERVAL% >> "%DEV%\sync.log" 2>&1"
call :waitfor "http://127.0.0.1:%COUNTER_PORT%/login/" counter.log
if errorlevel 1 goto :stopfail

set "LOGIN=biller / biller123"
if exist "%DEV%\master\.empty" set "LOGIN=the users you create in Setup - Users"
echo.
echo   ------------------------------------------------------------------------
echo     Master   (Accounts)   http://127.0.0.1:%MASTER_PORT%      admin  / admin123
echo     Counter %DEV_TERMINAL% (billing)  http://127.0.0.1:%COUNTER_PORT%      %LOGIN%
echo     Sync every %DEV_SYNC_INTERVAL% s. Offline test, in a second Command Prompt:
echo         start-dev-windows.bat --stop-master    then    start-dev-windows.bat --master-only
echo     Logs: var\dev\*.log
echo   ------------------------------------------------------------------------
echo.
if "%BROWSER%"=="1" start "" "http://127.0.0.1:%COUNTER_PORT%"
goto :running

:nocounter
echo.
echo   ------------------------------------------------------------------------
echo     Master   (Accounts)   http://127.0.0.1:%MASTER_PORT%      admin  / admin123
echo     Counter not started: in Setup ^> Counters create counter %DEV_TERMINAL% with secret
echo     %DEV_TERMINAL_SECRET%, tick its companies, then run this again (without --flush).
echo     Logs: var\dev\*.log
echo   ------------------------------------------------------------------------
echo.
if "%BROWSER%"=="1" start "" "http://127.0.0.1:%MASTER_PORT%"

:running
echo Merdiban is running. Press any key in THIS window to stop everything.
echo ^(Closed it by mistake? Just start again - it clears the old windows first.^)
pause >nul
call :killall
echo Stopped.
goto :end

:masteronly
echo Master is running again on http://127.0.0.1:%MASTER_PORT% - waiting bills sync within a few seconds.
echo It stops with the main Merdiban window (or: start-dev-windows.bat --stop-master).
goto :end

:stopmaster
call :killmaster
echo Master stopped - the counter keeps billing offline.
goto :end

rem ================================================================ subroutines
:usemaster
set "MERDIBAN_VAR_DIR=%DEV%\master"
set "DJANGO_SETTINGS_MODULE=merdiban.settings.master"
exit /b 0

:usecounter
set "MERDIBAN_VAR_DIR=%DEV%\counter-%DEV_TERMINAL%"
set "DJANGO_SETTINGS_MODULE=merdiban.settings.biller"
exit /b 0

:waitfor
rem Wait until a URL answers (max ~60 s).
"%VPY%" -c "import sys,time,urllib.request as u;exec('for i in range(120):\n try:\n  u.urlopen(sys.argv[1],timeout=1);sys.exit(0)\n except OSError: time.sleep(0.5)\nsys.exit(1)')" "%~1"
if not errorlevel 1 exit /b 0
echo Timed out waiting for %~1 - see var\dev\%~2
exit /b 1

:killmaster
taskkill /f /t /fi "WINDOWTITLE eq Merdiban dev MASTER*" >nul 2>nul
exit /b 0

:killall
call :killmaster
taskkill /f /t /fi "WINDOWTITLE eq Merdiban dev COUNTER*" >nul 2>nul
taskkill /f /t /fi "WINDOWTITLE eq Merdiban dev SYNC*" >nul 2>nul
exit /b 0

:nocurl
echo This Windows has no curl.exe / tar.exe ^(Windows 10 older than 2018?^).
echo Install Python 3.12 from python.org ^(tick "Add python.exe to PATH"^) and run this again.
goto :fail

:novenv
echo Could not create the Python environment with: %BOOT%
goto :fail

:stopfail
call :killall

:fail
echo.
echo Merdiban did not start - see the message above.
pause
exit /b 1

:end
endlocal
