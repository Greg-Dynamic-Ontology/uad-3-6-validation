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
if not exist "regression-partition.json" (
    echo ERROR: Run Phase 1 first.
    exit /b 1
)
echo Phase 2 - interactive tests in Local (3).
echo Keep UAD and GraphDB running. Replenish two development credits first.
echo Use the prepared test user, credential set 3; set 4 for email verification.
echo Follow the IT-75 LQAS for SESSION IDENTIFIED and SESSION ENDED.
echo Let tests upload reports and close their browsers.
echo This replaces regression-phase-2.log. Do not edit tests between phases.
".venv\Scripts\python.exe" -B -u "%~dp0regression_phase_runner.py" 2
set "phase_exit=%ERRORLEVEL%"
echo Combined regression exit code: %phase_exit%
echo Log: %~dp0regression-phase-2.log
echo Keep both phase logs and regression-partition.json for analysis.
exit /b %phase_exit%
