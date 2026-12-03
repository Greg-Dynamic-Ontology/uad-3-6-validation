@echo off
setlocal DisableDelayedExpansion

cd /d "%~dp0"
if errorlevel 1 exit /b 1

if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Project virtual-environment Python was not found.
    exit /b 1
)

echo ====================================================
echo UAD 3.6 Validation - Full Interactive Regression
echo ====================================================
echo.
echo Before continuing:
echo   Local     - UAD server must be running.
echo   Local (2) - GraphDB must be available.
echo   Local (3) - Run this script and answer test prompts.
echo.
echo WorkOS setup for this regression run:
echo Use credential set 1 from mSecure:
echo   WorkOS - UAD 3.6 / WORKOS_CLIENT_ID
echo Use the same Client ID as the running UAD server.
echo.

set "WORKOS_CLIENT_ID="
set /p "WORKOS_CLIENT_ID=WorkOS test Client ID: "

if not defined WORKOS_CLIENT_ID (
    echo ERROR: A WorkOS Client ID is required.
    exit /b 1
)

set "WORKOS_REDIRECT_URI=http://localhost:4000/auth/callback"
set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"

echo.
echo Redirect URI: http://localhost:4000/auth/callback
echo This URI must be registered in the same WorkOS environment.
echo IT-2R5S1 does not require an API key.
echo.
echo Complete sign-in in each browser opened by a test.
echo Use credential set 3 for the prepared customer user.
echo Use credential set 4 if email verification is requested.
echo.
echo Follow each test's instructions and terminal confirmations.
echo Enter confirmation phrases here in Local (3).
echo Let the tests control and close their own browsers.
echo Do not upload reports or click Sign out unless instructed.
echo.
echo Tests requiring credits or other prepared data still require
echo their documented setup. This script does not provision data.
echo Before Phase 2, verify development credits are available.
echo If needed, run run-app-add-2-credits.bat in another CMD window.
echo.
echo Pytest output will appear here and be saved to:
echo   %~dp0regression-test.log
echo The previous log will be replaced.
echo.
pause

REM The child inherits terminal input.
REM Read output in chunks so prompts without newlines remain visible.
REM Merge standard error with standard output and preserve pytest's exit code.
".venv\Scripts\python.exe" -B -u "%~dp0regression_log_runner.py"
set "regression_exit_code=%ERRORLEVEL%"

echo.
echo ====================================================
echo Regression finished with exit code %regression_exit_code%.
echo Review both pytest phase summaries above.
echo Log: %~dp0regression-test.log
echo ====================================================
echo.
pause

exit /b %regression_exit_code%
