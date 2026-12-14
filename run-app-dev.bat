@echo off
setlocal

cd /d "%~dp0"
if errorlevel 1 exit /b 1

echo ====================================================
echo UAD 3.6 Validation - Developer Experience
echo ====================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Project virtual-environment Python was not found.
    exit /b 1
)

if not exist "config\configuration.developer.ttl" (
    echo ERROR: Developer configuration was not found.
    exit /b 1
)

if not exist "utilities\customer-validation\run_server.py" (
    echo ERROR: The credential-prompting server launcher was not found.
    exit /b 1
)

copy /Y "config\configuration.developer.ttl" "config\configuration.ttl" >nul
if errorlevel 1 (
    echo ERROR: Could not select Developer configuration.
    exit /b 1
)

REM Keep supplied values. The Python launcher prompts only for missing settings.
if not defined WORKOS_REDIRECT_URI set "WORKOS_REDIRECT_URI=http://localhost:4000/auth/callback"

echo Developer configuration selected.
echo.
echo Use mSecure for missing credentials. Secret prompts hide your input.
echo.
echo Application: http://localhost:4000/login
echo.
echo Keep this terminal open while using UAD.
echo Stop the server with Ctrl+C.
echo.

".venv\Scripts\python.exe" -B "utilities\customer-validation\run_server.py"
set "uad_exit_code=%ERRORLEVEL%"

echo.
echo Server launcher exited with code %uad_exit_code%.
exit /b %uad_exit_code%