@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%USERPROFILE%\projects\uad-3-6-validation" || exit /b 2
if not exist "tests\test_it_84_*.py" exit /b 2
set "files="
for %%F in (tests\test_it_84_*.py) do call set "files=%%files%% %%F"
call save-test-workos-values.bat %files% -v --tb=short -W error
exit /b %errorlevel%
