@echo off
rem Start a Merdiban COUNTER (biller) on Windows: local billing app + background sync to the Master.
rem Billing works even when the Master / LAN is down; bills sync when it comes back.
rem First run: creates deploy\counter.conf from the example and stops so you can edit it.
setlocal EnableExtensions
cd /d "%~dp0"
set "ROOT=%CD%"
set "CONF=%ROOT%\deploy\counter.conf"

if exist "%CONF%" goto :haveconf
copy "%ROOT%\deploy\counter.conf.example" "%CONF%" >nul
echo Created %CONF%
echo Edit it (Master address, counter code and secret), then run this script again.
pause
exit /b 1

:haveconf
for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%CONF%") do set "%%A=%%B"
set "PYTHONUNBUFFERED=1"
set "DJANGO_SETTINGS_MODULE=merdiban.settings.biller"
if not defined MERDIBAN_PORT set "MERDIBAN_PORT=8100"
if not defined MERDIBAN_OPEN_BROWSER set "MERDIBAN_OPEN_BROWSER=1"
set "LOGDIR=%ROOT%\var"
if defined MERDIBAN_VAR_DIR set "LOGDIR=%MERDIBAN_VAR_DIR%"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"
title Merdiban COUNTER %MERDIBAN_TERMINAL%

set "PY=%ROOT%\.venv\Scripts\python.exe"
if exist "%PY%" goto :havevenv
echo Creating Python environment (first run only)...
where py >nul 2>nul && (py -3 -m venv "%ROOT%\.venv") || (python -m venv "%ROOT%\.venv")
if not exist "%PY%" goto :nopython
"%PY%" -m pip install -q --upgrade pip
"%PY%" -m pip install -q -r "%ROOT%\requirements.txt"
if errorlevel 1 goto :failed

:havevenv
echo Checking local database...
"%PY%" manage.py migrate --noinput -v 0
if errorlevel 1 goto :failed
"%PY%" manage.py collectstatic --noinput -v 0
if errorlevel 1 goto :failed

rem First time only: connect to the Master and download companies, items, customers, users.
"%PY%" manage.py biller_setup --if-needed --master "%MERDIBAN_MASTER_URL%" --terminal "%MERDIBAN_TERMINAL%" --secret "%MERDIBAN_TERMINAL_SECRET%"
if errorlevel 1 goto :nosetup

rem Background sync worker in its own minimised window (closed again when this window stops).
start "Merdiban sync %MERDIBAN_TERMINAL%" /min "%PY%" manage.py sync_worker

if "%MERDIBAN_OPEN_BROWSER%"=="1" start "Merdiban browser" /min "%ROOT%\deploy\open-browser.bat" "http://127.0.0.1:%MERDIBAN_PORT%" "%LOGDIR%\browser"

echo.
echo   Merdiban COUNTER %MERDIBAN_TERMINAL% running on http://127.0.0.1:%MERDIBAN_PORT%   (close this window to stop)
echo   Syncing with %MERDIBAN_MASTER_URL% in the "Merdiban sync" window.
echo.
rem Bound to 127.0.0.1 only: nobody else on the LAN can open this counter's app.
"%PY%" -m waitress --listen=127.0.0.1:%MERDIBAN_PORT% --threads=4 merdiban.wsgi:application
taskkill /fi "WINDOWTITLE eq Merdiban sync %MERDIBAN_TERMINAL%*" >nul 2>nul
goto :end

:nosetup
echo.
echo Could not set up this counter. The FIRST start needs the Master running and reachable.
echo Check MERDIBAN_MASTER_URL, MERDIBAN_TERMINAL and MERDIBAN_TERMINAL_SECRET in %CONF%
goto :end

:nopython
echo Python 3 was not found. Install Python 3.11 or newer from python.org (tick "Add to PATH") and try again.
goto :end

:failed
echo.
echo Something went wrong - see the message above.

:end
pause
endlocal
