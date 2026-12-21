"""IT-92R1S2: lose the response after the last credit's acceptance commit."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
import subprocess
import sys
from threading import Barrier

from rdflib import Graph, Literal

from app.adapters.customer_validation_store import CustomerValidationStore as Store
from app.services import account_cycle_validation as cycles, validation_credits as credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase, snapshot,
)


KEY = "last-credit-92"
LOST_ACK = 72


def submit():
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    report = manifest.parent / json.loads(manifest.read_text(encoding="utf-8-sig"))["report_path"]
    return cycles.submit_new_cycle(
        account_id=ACCOUNT_ID, actor_id=USER_ID, package_name=report.name,
        content=report.read_text(encoding="utf-8-sig").encode(), request_key=KEY,
    )


def lose_response():
    # Child process only. Exit after the real connection manager commits and closes.
    original = Store.connection

    @contextmanager
    def connection(store):
        with original(store) as db:
            yield db
            accepted = db.execute(
                "SELECT 1 FROM cv_requests WHERE account_id=? AND request_key=?", (ACCOUNT_ID, KEY)
            ).fetchone()
        if accepted:
            os._exit(LOST_ACK)

    Store.connection = connection
    submit()
    raise AssertionError("Acceptance was never interrupted")


def test_lost_acknowledgement_after_last_credit_commit(purchase, tmp_path):
    p = purchase
    order = p.prepare()
    assert p.capture(order).is_success
    with p.store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)", (ACCOUNT_ID, USER_ID))
        lot, = db.execute("SELECT lot_id FROM cv_credit_lots").fetchone()
    credits.request_credit_refund(
        store=p.store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
        purchase_id=order["purchase_id"], lot_id=lot, quantity=499,
        idempotency_key="hold-499", provider=p.provider,
    )
    assert cycles.CycleStore(p.store).available_credits(ACCOUNT_ID) == 1
    path = p.store.path
    assert path.parent == tmp_path.resolve()
    child = subprocess.run(
        [sys.executable, "-c", f"from {__name__} import lose_response; lose_response()"],
        cwd=cycles.ROOT, env=dict(os.environ, UAD_CUSTOMER_STORE=str(path)),
        capture_output=True, text=True, timeout=60,
    )
    assert child.returncode == LOST_ACK, child.stderr
    committed = snapshot(path)
    (account, key, _, cycle_id), = committed["cv_requests"]
    assert (account, key) == (ACCOUNT_ID, KEY)
    assert len(committed["cv_cycles"]) == len(committed["cv_attempts"]) == 1

    def debit():
        rows = snapshot(path)["cv_credit_history"]
        (event_id, event), = [(i, json.loads(doc)) for i, doc in rows
                              if json.loads(doc).get("event_type") == "validation_credit_consumed"]
        assert event["validation_cycle_id"] == cycle_id
        assert event["customer_account_id"] == ACCOUNT_ID and event["quantity"] == 1
        assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 0
        return event_id

    debit_id = debit()
    gate = Barrier(2, timeout=15)

    def retry():
        gate.wait()
        return submit(), debit()

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(retry) for _ in range(2)]
        assert [f.result(timeout=30) for f in futures] == [(cycle_id, debit_id)] * 2

    graph = Graph()
    for _ in range(2):
        progress = credits.recover_credit_provenance(
            store=Store(path), graph=graph, customer_account_id=ACCOUNT_ID,
            operator_id="operator92", authorize=lambda actor, account: (actor, account) == ("operator92", ACCOUNT_ID),
        )
        assert progress["synchronized"] == progress["total"] == 3
        node, = graph.subjects(FIN.changeKind, Literal("validation_credit_consumed"))
        assert set(graph.objects(node, FIN.ledgerEventId)) == {Literal(debit_id)}
        assert set(graph.objects(node, FIN.creditQuantity)) == {Literal(1)}
    assert snapshot(path) == committed
    p.provider.request_refund.assert_called_once()
