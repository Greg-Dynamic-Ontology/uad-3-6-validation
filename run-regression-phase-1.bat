@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
if errorlevel 1 exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Project Python not found.
    exit /b 1
)
if not exist "regression_phase_runner.py" (
    echo ERROR: Save regression_phase_runner.py in this directory first.
    exit /b 1
)
echo Phase 1 - unattended tests after this setup prompt.
echo Keep UAD running in Local and GraphDB available.
echo Run both phases sequentially in Local (3). Do not run other tests concurrently.
echo This starts a new partition manifest and replaces regression-phase-1.log.
echo Use credential set 1: mSecure WorkOS - UAD 3.6 / WORKOS_CLIENT_ID.
set "WORKOS_CLIENT_ID="
set /p "WORKOS_CLIENT_ID=WorkOS test Client ID, matching the UAD server: "
if not defined WORKOS_CLIENT_ID (
    echo ERROR: Client ID is required.
    exit /b 1
)
set "WORKOS_REDIRECT_URI=http://localhost:4000/auth/callback"
".venv\Scripts\python.exe" -B -u "%~dp0regression_phase_runner.py" 1
set "phase_exit=%ERRORLEVEL%"
echo Phase 1 exit code: %phase_exit%
echo Log: %~dp0regression-phase-1.log
echo Next: replenish two development credits, then run-regression-phase-2.bat.
exit /b %phase_exit%
