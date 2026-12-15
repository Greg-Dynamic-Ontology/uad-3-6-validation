"""FIX-01 / IS-7R2S2. Exercise the real CLI against disposable data only."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from uuid import uuid4

import pytest

from app.services.account_cycle_validation import CycleStore

ROOT = Path(__file__).resolve().parents[2]
UTILITY = Path("utilities/customer-validation/add_development_test_credit.py")
PROFILE = Path("tests/fixtures/it_64/r1/s1/customer-profile.json")
ACCOUNT = "is7-synthetic-account"
USER = "is7-synthetic-validator"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    # Keep both the default store and the explicit override inside this test.
    root = tmp_path / "uad"
    db_path = root / "data/customer-validation.sqlite3"
    db_path.parent.mkdir(parents=True)
    for relative in (UTILITY, PROFILE):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / UTILITY, root / UTILITY)
    shutil.copytree(ROOT / "app", root / "app",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".env*"))
    (root / PROFILE).write_text(json.dumps({
        "customer_account_id": ACCOUNT, "user_account_id": USER,
    }), encoding="utf-8")

    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(db_path))
    store = CycleStore()
    assert store.store.path == db_path.resolve()
    store.initialize()
    with store.store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (USER, "fake-workos-user", "Test Validator", "12025550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (ACCOUNT, "Test", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (ACCOUNT, USER, "validator", 1))
    assert ledger(db_path) == (0, [])
    return root, db_path


def ledger(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        balance = db.execute(
            "SELECT COALESCE(SUM(remaining), 0) FROM cv_credit_lots WHERE account_id=?",
            (ACCOUNT,),
        ).fetchone()[0]
        events = [json.loads(row[0]) for row in db.execute("SELECT document FROM cv_credit_history")]
    return balance, events


def provision(root, db_path, deployment):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATH", "PATHEXT",
    }}
    env.update(UAD_DEPLOYMENT_ENVIRONMENT=deployment, UAD_CUSTOMER_STORE=str(db_path),
               TEMP=str(root), TMP=str(root), TMPDIR=str(root))
    markers = {key: uuid4().hex for key in (
        "WORKOS_API_KEY", "WORKOS_COOKIE_PASSWORD",
        "UAD_PAYMENT_PROVIDER_API_KEY", "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET",
    )}
    env.update(markers)
    # Even a correct acknowledgment and valid membership must not authorize production.
    result = subprocess.run(
        [sys.executable, "-B", str(root / UTILITY), "--quantity", "2", "--apply"],
        cwd=root, env=env, input="DEVELOPMENT TEST DATA\n", capture_output=True,
        text=True, errors="replace", timeout=45,
    )
    output = result.stdout + "\n" + result.stderr
    for key, value in markers.items():
        if value in output:
            pytest.fail(f"IS-7R2S2: command disclosed {key}", pytrace=False)
    return result.returncode, output.lower().replace(str(root).lower(), "<test-root>")


@pytest.mark.parametrize("deployment", ["production", " Production "],
                         ids=["production", "normalized-production"])
def test_production_refuses_development_credits(sandbox, deployment):
    root, path = sandbox
    before = path.read_bytes()
    code, output = provision(root, path, deployment)
    balance, events = ledger(path)
    issues = []
    if code == 0:
        issues.append("command reported success")
    if "production" not in output or "traceback" in output:
        issues.append("missing controlled production refusal")
    if balance != 0 or events:
        issues.append(f"balance={balance}, history entries={len(events)}")
    if path.read_bytes() != before:
        issues.append("database changed")
    if (path.parent / "it64-setup-backups").exists():
        issues.append("backup created before refusal")
    assert not issues, "FIX-01 / IS-7R2S2: " + "; ".join(issues)


def test_dedicated_development_store_still_accepts_credits(sandbox):
    root, path = sandbox
    code, _ = provision(root, path, "development")
    assert code == 0
    balance, events = ledger(path)
    assert balance == 2
    assert len(events) == 1
    event = events[0]
    assert event["event_type"] == "development_test_credit_provisioned"
    assert event["customer_account_id"] == ACCOUNT
    assert event["actor_id"] == USER
    assert event["quantity"] == 2
    assert event["synthetic_test_data"] is True
