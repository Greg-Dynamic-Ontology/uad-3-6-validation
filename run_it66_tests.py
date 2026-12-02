r"""Run only IT-66 test files with visible browsers and interactive sign-in.

Save this file in the project root, beside run-app-user.bat.
Keep the application server running in Local. Run this in Local (3):
    .venv\Scripts\python.exe -B run_it66_tests.py

Additional pytest options can follow the script name, e.g. --collect-only.
"""

from pathlib import Path
import sys

import pytest


def main() -> int:
    root = Path(__file__).resolve().parent
    files = sorted((root / "tests").glob("test_it_66_*.py"))
    if not files:
        print("No IT-66 test files found. Save this script in the project root.")
        return 2
    print("IT-66 tests selected:", flush=True)
    for path in files:
        print(f"  {path.name}", flush=True)
    print(
        "\nKeep the server running in Local. Complete sign-in in each browser "
        "opened by a test. Let the test close its browser.\n"
        "This run stops at the first failure and prints its full traceback.",
        flush=True,
    )
    return pytest.main([
        *(str(path) for path in files),
        "--headed", "-s", "-v", "-x", "--tb=long", "-p", "no:cacheprovider",
        *sys.argv[1:],
    ])


if __name__ == "__main__":
    raise SystemExit(main())
