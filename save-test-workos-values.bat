@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Synthetic WorkOS settings for isolated pytest runs only.
rem Never put live credentials here. No values are saved to disk by this script.
rem Run from the repository root. Pass the test path and normal pytest options.
if "%~1"=="" (
    echo Usage: call save-test-workos-values.bat tests\test_example.py -vv
    exit /b 2
)
if not exist ".venv\Scripts\python.exe" (
    echo Run this command from the UAD repository root.
    exit /b 2
)

set "UAD_DEPLOYMENT_ENVIRONMENT=test"
set "WORKOS_API_KEY=sk_test_it80_synthetic"
set "WORKOS_CLIENT_ID=client_test_it80"
set "WORKOS_COOKIE_PASSWORD=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
set "WORKOS_REDIRECT_URI=https://testserver/auth/callback"

rem Execute the Python section below in the project virtual environment.
".venv\Scripts\python.exe" -B -c "import pathlib,sys; src=pathlib.Path(sys.argv.pop(1)); exec(compile(src.read_text(encoding='utf-8-sig').split('# BEGIN PYTHON' + chr(10),1)[1],str(src),'exec'))" "%~f0" %*
exit /b %ERRORLEVEL%

# BEGIN PYTHON
import os
import pytest

keys = (
    "WORKOS_API_KEY",
    "WORKOS_CLIENT_ID",
    "WORKOS_COOKIE_PASSWORD",
    "WORKOS_REDIRECT_URI",
)
synthetic = {key: os.environ[key] for key in keys}


class SyntheticWorkOS:
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item):
        # IS-8 removes secrets on application startup. Restore before fixtures
        # so each isolated test starts with the same synthetic environment.
        os.environ.update(synthetic)


sys.exit(pytest.main(sys.argv[1:], plugins=[SyntheticWorkOS()]))
