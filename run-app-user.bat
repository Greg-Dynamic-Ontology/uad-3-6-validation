@echo off
setlocal

cd /d "%~dp0"

echo ====================================================
echo UAD 3.6 Validation - User Experience
echo ====================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Project virtual environment was not found.
    pause
    exit /b 1
)

copy /Y "config\configuration.user.ttl" "config\configuration.ttl" >nul
if errorlevel 1 (
    echo ERROR: Could not select the User configuration.
    pause
    exit /b 1
)

echo Using User configuration.
echo Open your browser to:
echo     http://localhost:4000/login
echo.

".venv\Scripts\python.exe" -B "utilities\customer-validation\run_server.py"
set "uad_exit_code=%ERRORLEVEL%"

echo.
echo Server stopped.
pause
endlocal & exit /b %uad_exit_code%