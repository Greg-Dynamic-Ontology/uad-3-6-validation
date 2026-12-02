@echo off
setlocal

set "GRAPHDB_SHORTCUT=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Unknown\GraphDB Desktop.lnk"
set "GRAPHDB_URL=http://localhost:7200/rest/repositories"

call :check
if "%GRAPHDB_STATUS%"=="200" (
    echo GraphDB is already available at http://localhost:7200
    exit /b 0
)

if not exist "%GRAPHDB_SHORTCUT%" (
    echo ERROR: GraphDB Desktop shortcut was not found:
    echo "%GRAPHDB_SHORTCUT%"
    exit /b 1
)

echo Starting GraphDB Desktop...
start "" "%GRAPHDB_SHORTCUT%"

echo Waiting for GraphDB...
echo If GraphDB Desktop asks you to start the server, do so in its window.

for /l %%N in (1,1,24) do (
    call :check
    if not errorlevel 1 goto ready
    timeout /t 5 /nobreak >nul
)

echo ERROR: GraphDB did not become available within the startup wait.
echo Inspect the GraphDB Desktop window for its status.
exit /b 1

:ready
echo GraphDB is available at http://localhost:7200
exit /b 0

:check
set "GRAPHDB_STATUS="
for /f "delims=" %%S in ('curl.exe --silent --output NUL --write-out "%%{http_code}" --connect-timeout 2 --max-time 3 "%GRAPHDB_URL%"') do set "GRAPHDB_STATUS=%%S"
if "%GRAPHDB_STATUS%"=="200" exit /b 0
exit /b 1