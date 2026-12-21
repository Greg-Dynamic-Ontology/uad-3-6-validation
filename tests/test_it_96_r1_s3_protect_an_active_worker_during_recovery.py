"""IT-96R1S3. A running worker can still finish after the review cutoff."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from threading import Event
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore as Store
from app.services import account_cycle_validation as cycles
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase, snapshot,
)
from tests.test_it_92_r1_s2_an_acknowledgement_is_lost_after_sqlite_commits import submit


def test_protect_an_active_worker_during_recovery(purchase, tmp_path, monkeypatch):
    assert purchase.capture(purchase.prepare()).is_success
    path = purchase.store.path
    assert path.parent == tmp_path.resolve()
    with purchase.store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)", (ACCOUNT_ID, USER_ID))

    entered, release = Event(), Event()
    validate = cycles.validation_service.validate

    def pause(request):
        entered.set()
        assert release.wait(60), "Original worker was never released"
        return validate(request)

    engine = Mock(side_effect=pause)
    monkeypatch.setattr(cycles.validation_service, "validate", engine)
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(submit)
        try:
            if not entered.wait(45):
                worker.result(timeout=5)
                pytest.fail("Worker did not reach validation")
            before = snapshot(path)
            (attempt_id, cycle_id, document), = before["cv_attempts"]
            attempt = json.loads(document)
            assert attempt["state"] == "running" and not before.get("cv_results")
            assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 499
            # Advance the operator's review cutoff without sleeping or changing the ledger.
            cutoff = datetime.fromisoformat(attempt["started_at"]) + timedelta(minutes=1)
            for _ in range(2):
                status = cycles.recover_abandoned_attempt(
                    store=Store(path), account_id=ACCOUNT_ID, attempt_id=attempt_id,
                    confirm_abandoned=lambda candidate: False,
                )
                assert status == "unresolved"
            assert pool.submit(submit).result(timeout=10) == cycle_id
            assert not worker.done() and engine.call_count == 1
            assert snapshot(path) == before

            inspect = getattr(cycles, "list_unresolved_attempts", None)
            assert callable(inspect), "IT-96R1S3: missing authorized review of overdue running attempts"

            def review(actor, account=ACCOUNT_ID, threshold=cutoff):
                return inspect(store=Store(path), account_id=account, started_before=threshold,
                               operator_id=actor, authorize=lambda user, owner: (
                                   user == "operator96" and owner == ACCOUNT_ID))

            with pytest.raises(PermissionError):
                review("unauthorized")
            with pytest.raises(PermissionError):
                review("operator96", "another-account")
            assert not review("operator96", threshold=cutoff - timedelta(minutes=2))
            item, = review("operator96")
            assert item["attempt_id"] == attempt_id and item["cycle_id"] == cycle_id
            assert item["status"] == "unresolved"
            assert snapshot(path) == before
        finally:
            release.set()
        assert worker.result(timeout=90) == cycle_id

    assert not review("operator96")
    after = snapshot(path)
    assert len(after["cv_results"]) == len(after["cv_attempts"]) == engine.call_count == 1
    assert json.loads(after["cv_attempts"][0][-1])["state"] == "completed"
    assert after["cv_credit_history"] == before["cv_credit_history"]
    assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 499
