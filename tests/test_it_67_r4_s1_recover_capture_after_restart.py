"""IT-67R4S1: recover a lost capture notification across real process restarts.

Proposed recovery contract: authorized POST /credit-purchases/{id}/reconcile,
body {customer_account_id}, independently calls provider.verify_payment with
the recorded checkout_id. The adapter returns normalized verified payment facts.
The operation returns HTTP 200 after durable recovery.

Two fresh Python processes share only the temporary database and simulated
external provider facts. No payment notification is delivered. Identity and
provider are substituted; persistence, authorization and issuance remain real.
This covers explicit reconciliation, not a scheduled recovery worker or a live
provider. Browser state is checked through the server's customer status HTML.
"""
import json
import os
from pathlib import Path
from contextlib import closing
import sqlite3
import subprocess
import sys

from lxml import html

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, IDENTITY_ID, billing_client


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r4s1-merchant"


class CheckoutProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        return {"checkout_id": "checkout-r4s1",
                "checkout_url": "https://payments.example.test/checkout/r4s1",
                "merchant_environment": self.merchant_environment,
                "merchant_account_id": MERCHANT_ACCOUNT_ID}


def _restart_worker(event_path):
    # A new deployment receives its own credentials. Never depend on
    # inheriting the original application's payment secrets.
    os.environ["UAD_PAYMENT_ENVIRONMENT"] = "sandbox"
    os.environ["UAD_PAYMENT_MERCHANT_ACCOUNT_ID"] = MERCHANT_ACCOUNT_ID
    os.environ["UAD_PAYMENT_PROVIDER_API_KEY"] = "dummy-recovery-key"
    os.environ["UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET"] = "dummy-recovery-signing"
    from fastapi.testclient import TestClient
    from app.api import customer_validation_entry as entry
    from app import main

    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    calls = []

    class RecoveryProvider:
        merchant_environment = "sandbox"
        merchant_account_id = MERCHANT_ACCOUNT_ID

        def verify_payment(self, *, checkout_id):
            calls.append(checkout_id)
            assert checkout_id == event["checkout_id"]
            return dict(event)

        def verify_notification(self, **kwargs):
            raise AssertionError("Recovery must not depend on receiving the lost notification.")

    entry._checkout_provider = RecoveryProvider()
    entry._verified_identity = lambda request: {"id": IDENTITY_ID}
    url = f"/credit-purchases/{event['purchase_id']}"
    account = {"customer_account_id": ACCOUNT_ID}
    with TestClient(main.app) as client:
        before = client.get(url, params=account)
        recovery = client.post(url + "/reconcile", json=account)
        after = client.get(url, params=account)
        status = client.get(url + "/status", params=account)
    result = {
        "before_code": before.status_code, "before": before.json(),
        "recovery_code": recovery.status_code,
        "after_code": after.status_code, "after": after.json(),
        "status_code": status.status_code, "status_html": status.text,
        "provider_calls": calls,
    }
    print("RECOVERY_RESULT=" + json.dumps(result))


def _restart(event_path):
    root = Path(__import__("app").__file__).resolve().parent.parent
    completed = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--recovery-worker", str(event_path)],
        cwd=root, env={**os.environ, "PYTHONPATH": str(root)},
        capture_output=True, text=True, timeout=45, check=False,
    )
    assert completed.returncode == 0, (
        f"Restart harness failed:\n{completed.stdout}\n{completed.stderr}"
    )
    results = [line.removeprefix("RECOVERY_RESULT=") for line in completed.stdout.splitlines()
               if line.startswith("RECOVERY_RESULT=")]
    assert len(results) == 1
    return json.loads(results[0])


def _credits():
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        return (
            db.execute("SELECT * FROM cv_credit_lots ORDER BY rowid").fetchall(),
            db.execute("SELECT * FROM cv_credit_history ORDER BY event_id").fetchall(),
        )


def test_it_67_r4_s1_recover_capture_after_restart(billing_client, monkeypatch, tmp_path):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_checkout_provider", CheckoutProvider())
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r4s1", ACCOUNT_ID, "prior-payment", 17))
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert selected.status_code == 201
    accepted = billing_client.post(
        f"/credit-quotes/{selected.json()['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post("/credit-checkouts", json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    before = _credits()
    assert CycleStore().available_credits(ACCOUNT_ID) == 17
    # External provider has captured; local application never receives a webhook.
    event = {
        "event_id": "provider-query-r4s1", "payment_id": "payment-r4s1",
        "status": "captured", "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout.json()["checkout_id"],
        "amount_cents": quote["price_cents"], "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    event_path = tmp_path / "simulated-provider-capture.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    first = _restart(event_path)
    assert first["before_code"] == 200
    assert first["before"]["status"] == "pending"
    assert first["recovery_code"] == 200, (
        "IT-67R4S1: reconciliation after restart must independently verify "
        f"and complete the captured purchase; got HTTP {first['recovery_code']}."
    )
    assert first["provider_calls"] == [event["checkout_id"]]
    assert first["after_code"] == 200
    assert first["after"]["status"] == "paid"
    assert first["after"]["accepted_quote"] == quote

    lots, history = _credits()
    assert lots[0] == before[0][0]
    assert len(lots) == len(before[0]) + 1
    assert lots[1][1:] == (ACCOUNT_ID, event["payment_id"], 100)
    assert len(history) == len(before[1]) + 1
    issuance = json.loads(history[-1][1])
    assert issuance["purchase_id"] == purchase_id
    assert issuance["payment_id"] == event["payment_id"]
    assert issuance["quantity"] == 100
    assert issuance["catalog_version"] == quote["catalog_version"]

    # Lose all in-process deduplication again; retry must not issue again.
    second = _restart(event_path)
    assert second["before_code"] == 200
    assert second["before"] == first["after"]
    assert second["recovery_code"] == 200
    assert second["after"] == first["after"]
    assert _credits() == (lots, history)
    for result in (first, second):
        assert result["status_code"] == 200
        document = html.fromstring(result["status_html"])
        for test_id, expected in {
            "purchase-status": "Payment confirmed",
            "purchase-id": purchase_id,
            "purchase-account-id": ACCOUNT_ID,
            "available-credit-balance": "117",
        }.items():
            nodes = document.xpath('//*[@data-testid=$id]', id=test_id)
            assert len(nodes) == 1
            assert not nodes[0].xpath('ancestor-or-self::*[@hidden or @aria-hidden="true"]')
            assert nodes[0].text_content().strip() == expected


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--recovery-worker":
        _restart_worker(sys.argv[2])
    else:
        raise SystemExit("Run this file through pytest.")