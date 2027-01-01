@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
if errorlevel 1 exit /b 1

rem Phase 2: native Linux security regression, using the dedicated WSL venv.
rem The existing two-phase RDF runner still reserves regression-phase-2.log
rem for the interactive UI regression. Keep Linux evidence separate until
rem the runner and the pre-commit evidence contract support three phases.

set "test_file=tests/information-security-tests/test_is_8_r3_s1_do_not_write_process_memory_to_disk_when_uad_crashes.py"
set "log=regression-phase-2-linux.log"

if not exist "pyproject.toml" (
    echo ERROR: Run from the UAD project root.
    exit /b 1
)
if not exist "%test_file%" (
    echo ERROR: Native Linux security test not found.
    exit /b 1
)
where wsl.exe >nul 2>&1
if errorlevel 1 (
    echo ERROR: Windows Subsystem for Linux is unavailable.
    exit /b 1
)

rem Never discard an earlier Linux log when repeating this phase.
if exist "%log%" (
    set "archive=regression-evidence-archive\linux-%RANDOM%-%RANDOM%-%RANDOM%"
    call :archive_previous
    if errorlevel 1 exit /b 1
)

echo Phase 2 - native Linux security regression.
echo Ubuntu-26.04, dedicated Python 3.13 virtual environment.
echo Running the two native core-dump protection cases. Please wait.
echo Log: %~dp0%log%

rem WSL maps the current Windows project directory into the Linux filesystem.
rem Do not reuse the Windows virtual environment or create caches in the project.
wsl.exe -d Ubuntu-26.04 -- bash -lc "test -f pyproject.toml && exec ~/.venvs/uad-3-6-validation/bin/python -B -m pytest %test_file% -k native_linux_core_limit -v --color=no -p no:cacheprovider" > "%log%" 2>&1
set "pytest_exit=%ERRORLEVEL%"
set "phase_exit=%pytest_exit%"

rem A zero pytest exit alone is insufficient if a required native case skipped.
if not "%pytest_exit%"=="0" goto report
findstr /l /c:"test_is_8_r3_s1_native_linux_core_limit[staging] PASSED" "%log%" >nul
if errorlevel 1 goto incomplete
findstr /l /c:"test_is_8_r3_s1_native_linux_core_limit[production] PASSED" "%log%" >nul
if errorlevel 1 goto incomplete
goto report

:incomplete
set "phase_exit=1"
>>"%log%" echo ERROR: Both required native Linux cases must explicitly pass.

:report
>>"%log%" echo Linux pytest exit code: %pytest_exit%
>>"%log%" echo Linux regression exit code: %phase_exit%
type "%log%"
echo Log: %~dp0%log%
if not "%phase_exit%"=="0" (
    echo Phase 2 Linux regression is RED. Do not proceed to Phase 3.
    exit /b %phase_exit%
)
echo Phase 2 Linux regression is GREEN.
echo Run the interactive UI regression only when authorized.
exit /b 0

:archive_previous
mkdir "%archive%"
if errorlevel 1 (
    echo ERROR: Could not create an archive for the previous Linux evidence.
    exit /b 1
)
copy /b "%log%" "%archive%\%log%" >nul
if errorlevel 1 (
    echo ERROR: Could not preserve the previous Linux evidence.
    exit /b 1
)
fc /b "%log%" "%archive%\%log%" >nul
if errorlevel 1 (
    echo ERROR: Previous Linux evidence did not pass byte-for-byte verification.
    exit /b 1
)
echo Previous Linux evidence retained in %archive%.
exit /b 0
