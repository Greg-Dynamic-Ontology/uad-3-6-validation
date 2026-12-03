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
echo Let the tests control and close their own browsers.
echo Do not upload reports or click Sign out unless instructed.
echo.
echo Tests requiring credits or other prepared data still require
echo their documented setup. This script does not provision data.
echo Before Phase 2, verify development credits are available.
echo If needed, run run-app-add-2-credits.bat in another CMD window.
echo.
pause

echo Phase 1 - Standard regression
".venv\Scripts\python.exe" -B -m pytest tests --headed -s -vv --tb=long --durations=10 --maxfail=0 -p no:cacheprovider -m "not explicit_playwright"
set "phase1_exit_code=%ERRORLEVEL%"
if "%phase1_exit_code%"=="2" exit /b 2

echo.
echo Phase 2 - Explicit Playwright regression
echo Verify development credits before continuing.
pause
".venv\Scripts\python.exe" -B -m pytest tests --headed -s -vv --tb=long --durations=10 --maxfail=0 -p no:cacheprovider -m explicit_playwright
set "phase2_exit_code=%ERRORLEVEL%"
set "regression_exit_code=%phase1_exit_code%"
if not "%phase2_exit_code%"=="0" set "regression_exit_code=%phase2_exit_code%"
echo Phase 1 exit code: %phase1_exit_code%
echo Phase 2 exit code: %phase2_exit_code%

echo.
echo ====================================================
echo Regression finished with exit code %regression_exit_code%.
echo Review both pytest phase summaries above for passed, failed,
echo skipped, deselected, and error counts.
echo ====================================================
echo.
pause

exit /b %regression_exit_code%