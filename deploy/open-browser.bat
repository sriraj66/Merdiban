@echo off
rem Helper for start-counter.bat: wait for the billing app, then open it full screen.
rem --kiosk-printing makes bills print straight to the default printer with no dialog.
setlocal EnableExtensions
set "URL=%~1"
set "PROFILE=%~2"
timeout /t 4 /nobreak >nul

set "B=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if exist "%B%" goto :open
set "B=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if exist "%B%" goto :open
set "B=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if exist "%B%" goto :open
set "B=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if exist "%B%" goto :open
set "B=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if exist "%B%" goto :open
start "" "%URL%"
exit

:open
start "" "%B%" --kiosk --kiosk-printing --no-first-run --user-data-dir="%PROFILE%" "%URL%"
endlocal
exit
