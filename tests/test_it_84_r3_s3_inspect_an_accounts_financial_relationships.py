"""IT-84R3S3. Proposed read-only financial view for a verified billing user.

Freshness compares the requested account's RDF with its committed ledger.
The caller supplies the authenticated user ID, never a client-selected role.
"""
import json

import pytest
from rdflib import Graph, Literal

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import customer_invitations, validation_credits
from app.services.account_cycle_validation import CreditRepository, CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN, snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def test_inspect_an_accounts_financial_relationships(billing_client, tmp_path, monkeypatch):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    CycleStore(store).initialize()
    provider = CaptureProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id})
    assert checkout.status_code == 201
    order = checkout.json()
    event = dict(**account, event_id="evt_IT84", payment_id="pi_IT84", status="captured",
                 purchase_id=order["purchase_id"], checkout_id=order["checkout_id"],
                 merchant_environment=provider.merchant_environment,
                 merchant_account_id=provider.merchant_account_id,
                 amount_cents=210000, currency="USD", card_number="4242424242424242",
                 secret="sk_test_synthetic_IT84")
    response = billing_client.post("/payment-notifications", content=json.dumps(event),
                                   headers={"Payment-Signature": "synthetic-verified-r3s1"})
    assert response.status_code == 200, response.text
    before = snapshot(store)
    (event_id, document), = before["cv_credit_history"]
    issued = json.loads(document)
    assert issued["kind"] == "purchased_credits_issued"
    assert issued["quantity"] == quote["quantity"] == 500
    assert issued["purchase_id"] == order["purchase_id"]
    assert issued["payment_id"] == event["payment_id"]


    lot = validation_credits.ValidationCreditLot(
        issued["lot_id"], ACCOUNT_ID, issued["payment_id"], issued["quantity"],
    )
    with store.connection() as db:
        repo = CreditRepository(db, validation_cycle_id="cycle-replay-84")
        validation_credits.consume_validation_credit(lot, USER_ID, repo, repo)

    committed = snapshot(store)
    (_, _), (debit_id, debit_doc) = committed["cv_credit_history"]
    assert json.loads(debit_doc)["event_type"] == "validation_credit_consumed"
    assert CycleStore(store).available_credits(ACCOUNT_ID) == 499

    other = "private-account-84"
    with store.connection() as db:
        customer_invitations._initialize(db)
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)", (other, "Private customer"))
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, 1)",
                   ("private-user", "private-identity", "Private user", "12025550124"))

        def grant(account_id, user, suffix):
            lot_id = "grant-" + suffix
            signup = "signup:" + user
            version = "offer-" + suffix
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 7)", (lot_id, account_id, signup))
            db.execute("INSERT INTO customer_signup_grants VALUES (?, ?, 'solo', '{}', ?, 7, ?)",
                       (user, account_id, lot_id, issued["effective_at"]))
            db.execute("INSERT INTO appraiser_license_grants VALUES ('CO', ?, ?, ?)",
                       (suffix, lot_id, version))
            CreditRepository(db).record(
                kind="introductory_credits_granted", source="signup", customer_account_id=account_id,
                lot_id=lot_id, onboarding_event=signup, offer_version=version, quantity=7,
                license_number=suffix, issuing_state="CO",
            )
            return db.execute("SELECT last_insert_rowid()").fetchone()[0]

        grant_id = grant(ACCOUNT_ID, USER_ID, "84")
        repo = CreditRepository(db, validation_cycle_id="cycle-grant-84")
        complimentary = validation_credits.ValidationCreditLot("grant-84", ACCOUNT_ID, "signup:" + USER_ID, 7)
        validation_credits.consume_validation_credit(complimentary, USER_ID, repo, repo)
        used_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        private_id = grant(other, "private-user", "private-84")

    graph = Graph()
    for key in (event_id, debit_id, grant_id, used_id, private_id):
        result = validation_credits.sync_credit_provenance(store=store, event_id=key, graph=graph)
        assert result["provenance_status"] == "synchronized"
    before = snapshot(store)
    assert CycleStore(store).available_credits(ACCOUNT_ID) == 505
    inspect = getattr(validation_credits, "inspect_credit_provenance", None)
    assert callable(inspect), "IT-84R3S3: missing account financial provenance view"

    def view(account_id):
        original = set(graph)
        try:
            return inspect(store=store, graph=graph, customer_account_id=account_id, user_id=USER_ID)
        finally:
            assert set(graph) == original
            assert snapshot(store) == before

    with pytest.raises(PermissionError):
        view(other)
    report = view(ACCOUNT_ID)
    assert report["freshness"] == "current"
    assert report["discrepancies"] == []
    assert report["ledger_available"] == 505
    rows = {item["event_id"]: item for item in report["events"]}
    assert len(report["events"]) == len(rows) == 4
    assert set(rows) == {event_id, debit_id, grant_id, used_id}
    assert rows[event_id]["purchase_id"] == order["purchase_id"]
    assert rows[grant_id]["offer_version"] == "offer-84"
    for effect, origin, cycle in ((debit_id, event_id, "cycle-replay-84"),
                                  (used_id, grant_id, "cycle-grant-84")):
        assert rows[effect]["origin_event_id"] == origin
        assert rows[effect]["operation_id"] == cycle
        assert rows[effect]["available_delta"] == -1

    # Leave the other account fully synchronized while one local effect is missing.
    subject, = graph.subjects(FIN.ledgerEventId, Literal(used_id))
    graph.remove((subject, None, None))
    stale = view(ACCOUNT_ID)
    assert stale["freshness"] == "incomplete"
    assert stale["ledger_available"] == 505
    assert any(d["kind"] == "missing" and d["event_id"] == used_id for d in stale["discrepancies"])
    for output in (report, stale):
        serialized = json.dumps(output)
        for sensitive in ("private-", event["secret"], event["card_number"], order["checkout_url"]):
            assert sensitive not in serialized
