"""Run all six IT-67R3 scenarios against the saved application.

Save this file at the project root and run with the project's Python.
No live server, sign-in, credit replenishment, or real payment is required.
"""
from pathlib import Path
import subprocess
import sys


TEST_FILES = (
    "test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once.py",
    "test_it_67_r3_s2_preserve_balance_when_payment_is_not_captured.py",
    "test_it_67_r3_s3_do_not_trust_browser_success_redirect.py",
    "test_it_67_r3_s4_reject_unauthenticated_provider_notification.py",
    "test_it_67_r3_s5_hold_inconsistent_capture_for_reconciliation.py",
    "test_it_67_r3_s6_apply_payment_notifications_once.py",
)


def main():
    root = Path(__file__).resolve().parent
    # Also allow running a downloaded copy while the terminal is at project root.
    if not (root / "pyproject.toml").is_file():
        root = Path.cwd()
    missing = [name for name in TEST_FILES if not (root / "tests" / name).is_file()]
    if not (root / "pyproject.toml").is_file() or missing:
        print("Run from the UAD project root with all six scenario files saved.", file=sys.stderr)
        for name in missing:
            print(f"Missing: tests/{name}", file=sys.stderr)
        return 2
    print("IT-67R3 regression: all six scenarios; continue through failures.", flush=True)
    for name in TEST_FILES:
        print(f"  {name}", flush=True)
    command = [
        sys.executable, "-B", "-m", "pytest",
        *(str(root / "tests" / name) for name in TEST_FILES),
        "-vv", "--tb=long", "-p", "no:cacheprovider", "--maxfail=0",
    ]
    return subprocess.run(command, cwd=root, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())