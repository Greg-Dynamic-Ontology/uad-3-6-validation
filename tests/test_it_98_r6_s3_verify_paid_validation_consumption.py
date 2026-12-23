"""IT-98R6S3. Trace one paid cycle and its covered correction to a synthetic capture."""
import hmac
import json
import socket
import time
import pytest
from lxml import etree
from app.services.account_cycle_validation import ROOT
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import IDENTITY_ID, USER_ID

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize('sandbox', ['production'], indirect=True)
def test_verify_paid_validation_consumption(sandbox, billing_client, monkeypatch, tmp_path):
    def offline(*args, **kwargs):
        pytest.fail("External connection attempted during simulated capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, calls = sandbox
    ledger = CycleStore()
    ledger.initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it98-r6-s3-order"},
    )
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["merchant_environment"] == mode == "production"
    assert pending["merchant_account_id"] == merchant
    assert pending["status"] == "pending" and _credits() == ([], [])
    (form, _), = [call for call in calls if call != "account"]
    session = {
        "object": "checkout.session", "id": pending["checkout_id"], "mode": "payment",
        "client_reference_id": form["client_reference_id"][0], "livemode": True,
        "status": "complete", "payment_status": "paid", "payment_intent": "pi_IT98Once",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }
    before = ledger.available_credits(ACCOUNT_ID)
    timestamp = int(time.time())

    def notify(event_id="evt_IT98Once", *, older=False):
        event = {
            "id": event_id, "object": "event", "type": "checkout.session.completed",
            "created": timestamp - 60 if older else timestamp, "livemode": True,
            "account": merchant, "data": {"object": {**session, "payment_status": "unpaid" if older else "paid"}},
        }
        raw = json.dumps(event).encode()
        stamp = str(int(time.time()))
        digest = hmac.digest(b"whsec_IT98live", stamp.encode() + b"." + raw, "sha256").hex()
        return billing_client.post(
            "https://testserver/payment-notifications", content=raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": f"t={stamp},v1={digest}"},
        )
    assert notify().is_success
    paid = _read_purchase(purchase_id)
    assert paid["status"] == "paid" and paid["payment_id"] == session["payment_intent"]
    lots, history = _credits()
    (lot, owner, payment, quantity), = lots
    assert (owner, payment, quantity) == (ACCOUNT_ID, paid["payment_id"], quote["quantity"])
    assert before == 0 and ledger.available_credits(ACCOUNT_ID) == quantity

    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    assert ledger.store.path.parent == tmp_path.resolve()
    with ledger.store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, 'solo', '{}', CURRENT_TIMESTAMP)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])
        db.execute("INSERT INTO appraiser_verifications VALUES (?, '0009711', 'CO', CURRENT_DATE, 'asc-9711')",
                   (ACCOUNT_ID,))
    report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    corrected = report.read_text(encoding="utf-8-sig")
    account = {"customer_account_id": ACCOUNT_ID}
    payload = {**account, "package_name": report.name, "xml_text": corrected}
    root = etree.fromstring(corrected.encode())
    date, = root.xpath(".//m:AppraisalReportEffectiveDate", namespaces={"m": etree.QName(root).namespace})
    date.text = "invalid-date"
    payload["xml_text"] = etree.tostring(root, encoding="unicode")
    headers = {"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"}
    started = billing_client.post("/validation-cycles", params=account, json=payload,
                                  headers={**headers, "Idempotency-Key": "it98-start"})
    assert started.status_code == 201, started.text[:250]
    cycle_id = started.json()["validation_cycle_id"]
    first = ledger.detail(cycle_id, ACCOUNT_ID)
    assert first["cycle"]["state"] == "open" and first["current_result"]["findings"]
    after = _credits()
    assert after[0] == [(lot, owner, payment, quantity - 1)]
    assert ledger.available_credits(ACCOUNT_ID) == quantity - 1
    response = billing_client.post(
        f"/validation-cycles/{cycle_id}/resubmit", params=account,
        headers={**headers, "Idempotency-Key": "it98-correction"},
        json={**payload, "xml_text": corrected},
    )
    assert response.status_code in (200, 201), response.text[:250]
    latest = ledger.detail(cycle_id, ACCOUNT_ID)["current_result"]
    assert latest["validation_cycle_id"] == cycle_id
    assert latest["validation_result_id"] != first["current_result"]["validation_result_id"]
    assert ledger.available_credits(ACCOUNT_ID) == quantity - 1
    assert _credits() == after
    assert after[1][:len(history)] == history
    (_, document), = after[1][len(history):]
    debit = json.loads(document)
    assert debit['event_type'] == 'validation_credit_consumed'
    assert debit['customer_account_id'] == ACCOUNT_ID
    assert debit["quantity"] == 1 and debit["validation_cycle_id"] == cycle_id
    assert debit["validation_credit_lot_id"] == lot
    with ledger.store.connection() as db:
        issuance = db.execute("SELECT merchant_environment, payment_id, purchase_id, lot_id FROM payment_credit_issuances WHERE lot_id=?", (lot,)).fetchall()
    assert [tuple(row) for row in issuance] == [(mode, payment, purchase_id, lot)]
