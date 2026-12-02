"""Run all three IT-67R4 interruption/recovery scenarios.

Save at project root. Uses temporary data, simulated payments and local browser
rendering. No running server, sign-in or credit replenishment is needed.
"""
from pathlib import Path
import subprocess
import sys

TEST_FILES = (
    "test_it_67_r4_s1_recover_capture_after_restart.py",
    "test_it_67_r4_s2_avoid_partial_confirmation_commits.py",
    "test_it_67_r4_s3_recover_receipt_delivery_without_repeating_payment.py",
)


def main():
    root = Path(__file__).resolve().parent
    if not (root / "pyproject.toml").is_file():
        root = Path.cwd()
    missing = [name for name in TEST_FILES if not (root / "tests" / name).is_file()]
    if not (root / "pyproject.toml").is_file() or missing:
        print("Run from the UAD project root with all three scenario files saved.", file=sys.stderr)
        for name in missing:
            print(f"Missing: tests/{name}", file=sys.stderr)
        return 2
    print("IT-67R4 regression: all three scenarios; continue through failures.", flush=True)
    for name in TEST_FILES:
        print(f"  {name}", flush=True)
    return subprocess.run([
        sys.executable, "-B", "-m", "pytest",
        *(str(root / "tests" / name) for name in TEST_FILES),
        "-vv", "--tb=long", "-p", "no:cacheprovider", "--maxfail=0",
    ], cwd=root, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())