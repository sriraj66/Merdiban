@echo off
rem Start the Merdiban MASTER (Accounts + sync API) on Windows.
rem First run: creates deploy\master.conf from the example and stops so you can edit it.
setlocal EnableExtensions
cd /d "%~dp0"
set "ROOT=%CD%"
set "CONF=%ROOT%\deploy\master.conf"
title Merdiban MASTER

if exist "%CONF%" goto :haveconf
copy "%ROOT%\deploy\master.conf.example" "%CONF%" >nul
echo Created %CONF%
echo Edit it (LAN IP, secret key, PostgreSQL password), then run this script again.
pause
exit /b 1

:haveconf
rem Load KEY=VALUE lines; lines starting with # are skipped.
for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%CONF%") do set "%%A=%%B"
set "PYTHONUNBUFFERED=1"
set "DJANGO_SETTINGS_MODULE=merdiban.settings.master"
if not defined MERDIBAN_HOST set "MERDIBAN_HOST=0.0.0.0"
if not defined MERDIBAN_PORT set "MERDIBAN_PORT=8000"
if not defined MERDIBAN_THREADS set "MERDIBAN_THREADS=8"

set "PY=%ROOT%\.venv\Scripts\python.exe"
if exist "%PY%" goto :havevenv
echo Creating Python environment (first run only)...
where py >nul 2>nul && (py -3 -m venv "%ROOT%\.venv") || (python -m venv "%ROOT%\.venv")
if not exist "%PY%" goto :nopython
"%PY%" -m pip install -q --upgrade pip
"%PY%" -m pip install -q -r "%ROOT%\requirements.txt"
if errorlevel 1 goto :failed

:havevenv
echo Checking database...
"%PY%" manage.py migrate --noinput -v 0
if errorlevel 1 goto :failed
"%PY%" manage.py collectstatic --noinput -v 0
if errorlevel 1 goto :failed

echo.
echo   Merdiban MASTER running on http://%MERDIBAN_HOST%:%MERDIBAN_PORT%   (close this window to stop)
echo   Counters use MERDIBAN_MASTER_URL=http://^<this-PC-LAN-IP^>:%MERDIBAN_PORT%
echo.
"%PY%" -m waitress --listen=%MERDIBAN_HOST%:%MERDIBAN_PORT% --threads=%MERDIBAN_THREADS% merdiban.wsgi:application
goto :end

:nopython
echo Python 3 was not found. Install Python 3.11 or newer from python.org (tick "Add to PATH") and try again.
goto :end

:failed
echo.
echo Something went wrong - see the message above (database settings in %CONF%?).

:end
pause
endlocal
