@echo off
setlocal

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
echo Complete sign-in in each browser opened by a test.
echo Use credential set 3 for the prepared customer user.
echo Use credential set 4 if an email verification code is requested.
echo.
echo Follow each test's instructions and terminal confirmations.
echo Let the tests control and close their own browsers.
echo Do not upload reports or click Sign out unless instructed.
echo.
echo Tests requiring credits or other prepared data still require
echo their documented setup. This script does not provision data.
echo.
pause

".venv\Scripts\python.exe" -B -m pytest tests --headed -s -vv --tb=long --durations=10 --maxfail=0 -p no:cacheprovider >"regression-test.log" 2>&1
set "regression_exit_code=%ERRORLEVEL%"

echo.
echo ====================================================
echo Regression finished with exit code %regression_exit_code%.
echo Review the pytest summary above for passed, failed,
echo skipped, deselected, and error counts.
echo ====================================================
echo.
pause

exit /b %regression_exit_code%