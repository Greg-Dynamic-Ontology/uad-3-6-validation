@echo off
setlocal EnableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "IT98_TESTS="
for %%F in (tests\test_it_98_*.py) do set "IT98_TESTS=!IT98_TESTS! %%F"
if not defined IT98_TESTS (
    echo No IT-98 tests found.
    popd
    exit /b 4
)
call save-test-workos-values.bat %IT98_TESTS% -v --tb=short
set "result=%errorlevel%"
popd
exit /b %result%
