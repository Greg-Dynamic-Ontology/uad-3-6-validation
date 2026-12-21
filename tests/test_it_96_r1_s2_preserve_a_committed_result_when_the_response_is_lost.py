"""IT-96R1S2. Lose the response only after committing a completed validation."""
from contextlib import contextmanager
import json
import os
import subprocess
import sys

from app.adapters.customer_validation_store import CustomerValidationStore as Store
from app.services import account_cycle_validation as cycles
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase, snapshot,
)
from tests import test_it_92_r1_s2_an_acknowledgement_is_lost_after_sqlite_commits as request_fixture


LOST_RESPONSE = 74


def stop_after_result_commit():
    """Child process only. Wait for the real connection manager to commit and close."""
    original = Store.connection

    @contextmanager
    def connection(store):
        with original(store) as db:
            yield db
            completed = db.execute("""
                SELECT 1 FROM cv_results r JOIN cv_attempts a USING (cycle_id)
                WHERE json_extract(a.document, '$.state')='completed'
            """).fetchone()
        if completed:
            os._exit(LOST_RESPONSE)

    Store.connection = connection
    request_fixture.submit()
    raise AssertionError("No completed validation was committed")


def test_preserve_a_committed_result_when_the_response_is_lost(purchase, tmp_path, monkeypatch):
    assert purchase.capture(purchase.prepare()).is_success
    path = purchase.store.path
    assert path.parent == tmp_path.resolve()
    with purchase.store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)", (ACCOUNT_ID, USER_ID))
    child = subprocess.run(
        [sys.executable, "-c", f"from {__name__} import stop_after_result_commit; stop_after_result_commit()"],
        cwd=cycles.ROOT, env=dict(os.environ, UAD_CUSTOMER_STORE=str(path)),
        capture_output=True, text=True, timeout=120,
    )
    assert child.returncode == LOST_RESPONSE, child.stderr
    before = snapshot(path)
    (owner, key, _, cycle_id), = before["cv_requests"]
    assert (owner, key) == (ACCOUNT_ID, request_fixture.KEY)
    (attempt_id, attempt_cycle, attempt), = before["cv_attempts"]
    assert attempt_cycle == cycle_id and json.loads(attempt)["state"] == "completed"
    (result_id, result_cycle, run_id, document), = before["cv_results"]
    saved = json.loads(document)
    assert result_cycle == cycle_id and saved["validation_attempt_id"] == attempt_id
    assert saved["validation_result_id"] == result_id and saved["validation_run_id"] == run_id
    issuance, debit = before["cv_credit_history"]
    assert json.loads(issuance[1])["quantity"] == 500
    assert json.loads(debit[1])["event_type"] == "validation_credit_consumed"
    assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 499

    # Retry through the customer API in a different process from the original worker.
    monkeypatch.setattr(purchase.client.app.state, "configuration_file", cycles.ROOT / "config/configuration.ttl")
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    report = manifest.parent / json.loads(manifest.read_text(encoding="utf-8-sig"))["report_path"]
    account = {"customer_account_id": ACCOUNT_ID}
    response = purchase.client.post(
        "/validation-cycles", params=account, headers={"Idempotency-Key": key},
        json=dict(**account, package_name=report.name, xml_text=report.read_text(encoding="utf-8-sig")),
    )
    assert response.is_success, response.text
    assert response.json()["validation_cycle_id"] == cycle_id
    detail = purchase.client.get(f"/validation-cycles/{cycle_id}", params=account)
    assert detail.is_success, detail.text
    assert detail.json()["current_result"] == saved
    assert snapshot(path) == before
    assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 499
