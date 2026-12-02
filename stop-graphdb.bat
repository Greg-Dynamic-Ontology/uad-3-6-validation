@echo off
setlocal

set "GRAPHDB_SHORTCUT=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Unknown\GraphDB Desktop.lnk"

echo Finish any running validation or GraphDB tests before continuing.
echo.
pause

if exist "%GRAPHDB_SHORTCUT%" start "" "%GRAPHDB_SHORTCUT%"

echo.
echo Quit GraphDB Desktop using its Windows system-tray menu.
echo Alternatively, close the GraphDB Desktop application window
echo and confirm shutdown when prompted.
echo.
echo Closing the Workbench browser tab does NOT stop GraphDB.
echo.
echo After confirming shutdown, return here.
pause

echo Checking that GraphDB is no longer accepting connections...

for /l %%N in (1,1,12) do (
    curl.exe --silent --output NUL --connect-timeout 2 --max-time 3 http://localhost:7200/rest/repositories
    if errorlevel 7 (
        if not errorlevel 8 goto unavailable
    )
    timeout /t 5 /nobreak >nul
)

echo Shutdown could not be confirmed.
echo Inspect GraphDB Desktop before proceeding.
exit /b 1

:unavailable
echo GraphDB is no longer accepting connections on localhost:7200.
echo This confirms unavailability, not whether shutdown completed cleanly.
exit /b 0