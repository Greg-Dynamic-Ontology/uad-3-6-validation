"""IS-4R2S4: a compromised provider secret is replaced without losing purchases.

Scenario (features/information-security/IS-4-...feature, @IS-4R2S4):
  Given an authorized operator replaces a provider secret
  When the approved rotation procedure completes
  Then the active integration uses the replacement secret
  And the retired secret cannot authorize new operations
  And unresolved purchases remain available for trusted reconciliation
  And rotation evidence does not contain either secret value

Derived from ADR-0024 (accepted 2026-12-10), rule 8: "add the replacement,
restart, verify, then revoke the old secret at the provider. Rotation
evidence records timestamps and identifiers only." The ADR leaves the
procedure details open, so this test ASSUMES only those four steps:

  1. Add the replacement: the operator configures a provider adapter that
     holds the replacement API credential and signing secret.
  2. Restart: UAD's configured provider (entry._checkout_provider, the seam
     used by IS-3 and IS-4R2S1) becomes the replacement adapter. UAD has no
     settings loader yet (ADR-0024 rule 4, IS-8R2), so the swap stands in for
     a restart with new settings.
  3. Verify: a new checkout succeeds through the replacement.
  4. Revoke: the simulated provider stops honouring the retired credential
     and signing secret.

"Rotation evidence" is modelled as everything UAD itself records while the
procedure runs: its log records and every row in its customer store. A
dedicated rotation record (who rotated what, when) is NOT assumed, because
ADR-0024 does not say whether UAD or an operator runbook keeps it.

The simulated provider and both secrets are synthetic sentinels created for
this test, never real credentials.

Expected results (stated here, not taken from the code's output):
  * The checkout started after rotation is created with the replacement
    credential, and the provider sees no use of the retired credential.
  * A notification signed with the retired signing secret is rejected (401)
    and issues no credits; a purchase stays pending.
  * A purchase left pending before rotation is reconciled through the
    replacement integration and becomes paid (HTTP 200, status "paid").
  * Neither secret appears in any log record or any stored customer-store row.

Deliberately left open: who may perform a rotation and how that is recorded
(ADR-0024 rule 7 and the access review), signing-secret overlap periods
(ADR-0024 outstanding items), and a dedicated rotation evidence record.

All data is temporary. Only external identity and the provider are
substituted.
"""

import hashlib
import hmac
import json
import logging
import secrets as secret_values
import sqlite3

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


PROVIDER_ORIGIN = "https://payments.example.test"
MERCHANT_ACCOUNT_ID = "is4-r2s4-provider-merchant"


class SimulatedProvider:
    """The provider's side: which credentials it currently honours."""

    def __init__(self):
        self.honoured_credentials = set()
        self.honoured_signing_secrets = set()
        self.checkouts = {}
        self.credentials_used = []

    def authorize(self, credential):
        self.credentials_used.append(credential)
        if credential not in self.honoured_credentials:
            raise PermissionError(f"credential {credential} is revoked")

    def revoke(self, credential, signing_secret):
        self.honoured_credentials.discard(credential)
        self.honoured_signing_secrets.discard(signing_secret)


class RotatableAdapter:
    """A UAD provider adapter configured with one credential set."""

    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = (PROVIDER_ORIGIN,)

    def __init__(self, provider, credential, signing_secret, label):
        self.provider = provider
        self.api_credential = credential
        self.notification_signing_secret = signing_secret
        self.label = label
        provider.honoured_credentials.add(credential)
        provider.honoured_signing_secrets.add(signing_secret)

    def create_checkout(self, **terms):
        self.provider.authorize(self.api_credential)
        number = len(self.provider.checkouts) + 1
        checkout_id = f"checkout-is4-r2s4-{number}"
        self.provider.checkouts[checkout_id] = {"credential": self.api_credential, "terms": terms}
        return {
            "checkout_id": checkout_id,
            "checkout_url": f"{PROVIDER_ORIGIN}/checkout/is4-r2s4-{number}",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    def verify_notification(self, *, raw_body, signature):
        expected = hmac.new(
            self.notification_signing_secret.encode(), raw_body, hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("notification signature does not match the active signing secret")
        return json.loads(raw_body)

    def verify_payment(self, *, checkout_id):
        self.provider.authorize(self.api_credential)
        return self.provider.checkouts[checkout_id]["capture"]


def _sign(secret, body):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _store_dump():
    path = CustomerValidationStore().path
    connection = sqlite3.connect(path)
    try:
        return "\n".join(connection.iterdump())
    finally:
        connection.close()


def test_is_4_r2_s4_replace_a_compromised_provider_secret(billing_client, monkeypatch, caplog):
    from app.api import customer_validation_entry as entry

    caplog.set_level(logging.DEBUG)
    CycleStore().initialize()
    provider = SimulatedProvider()
    retired_credential = "is4-r2s4-retired-credential-" + secret_values.token_hex(16)
    retired_signing = "is4-r2s4-retired-signing-" + secret_values.token_hex(16)
    replacement_credential = "is4-r2s4-replacement-credential-" + secret_values.token_hex(16)
    replacement_signing = "is4-r2s4-replacement-signing-" + secret_values.token_hex(16)
    secrets_under_test = (
        retired_credential, retired_signing, replacement_credential, replacement_signing,
    )

    origin = str(billing_client.base_url).rstrip("/")
    same_origin = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}
    account = {"customer_account_id": ACCOUNT_ID}

    def start_checkout(package_id, key):
        quote = billing_client.post("/credit-quotes", headers=same_origin, json={
            "customer_account_id": ACCOUNT_ID, "package_id": package_id,
        })
        assert quote.status_code == 201, f"SETUP: quote returned HTTP {quote.status_code}."
        accepted = billing_client.post(
            f"/credit-quotes/{quote.json()['quote_id']}/accept", headers=same_origin, json=account,
        )
        assert accepted.status_code == 200, f"SETUP: acceptance returned {accepted.status_code}."
        checkout = billing_client.post(
            "/credit-checkouts",
            headers=dict(same_origin, **{"Idempotency-Key": key}),
            json={"customer_account_id": ACCOUNT_ID, "quote_id": quote.json()["quote_id"]},
        )
        assert checkout.status_code == 201, f"SETUP: checkout returned {checkout.status_code}."
        return checkout.json(), accepted.json()

    def capture_for(checkout, accepted, suffix):
        return {
            "event_id": f"capture-is4-r2s4-{suffix}",
            "payment_id": f"payment-is4-r2s4-{suffix}",
            "status": "captured",
            "purchase_id": checkout["purchase_id"],
            "customer_account_id": ACCOUNT_ID,
            "checkout_id": checkout["checkout_id"],
            "amount_cents": accepted["price_cents"],
            "currency": accepted["currency"],
            "merchant_environment": "sandbox",
            "merchant_account_id": MERCHANT_ACCOUNT_ID,
        }

    # Before rotation: a purchase is started with the soon-to-be-retired secret
    # and is still unresolved when the operator rotates.
    retired = RotatableAdapter(provider, retired_credential, retired_signing, "retired")
    monkeypatch.setattr(entry, "_checkout_provider", retired)
    unresolved, unresolved_terms = start_checkout("uad-credits-100", "is4-r2s4-before")
    provider.checkouts[unresolved["checkout_id"]]["capture"] = capture_for(
        unresolved, unresolved_terms, "before",
    )

    # Given an authorized operator replaces a provider secret,
    # when the approved rotation procedure completes:
    replacement = RotatableAdapter(
        provider, replacement_credential, replacement_signing, "replacement",
    )
    monkeypatch.setattr(entry, "_checkout_provider", replacement)          # add + restart
    provider.credentials_used.clear()
    after, after_terms = start_checkout("uad-credits-500", "is4-r2s4-after")  # verify
    provider.revoke(retired_credential, retired_signing)                  # revoke

    # Then the active integration uses the replacement secret.
    assert provider.checkouts[after["checkout_id"]]["credential"] == replacement_credential, (
        "IS-4R2S4: the checkout started after rotation must use the replacement credential."
    )
    # And the retired secret cannot authorize new operations.
    forged = json.dumps(capture_for(after, after_terms, "forged")).encode()
    rejected = billing_client.post(
        "/payment-notifications", content=forged,
        headers={"Content-Type": "application/json",
                 "Payment-Signature": _sign(retired_signing, forged)},
    )
    assert rejected.status_code == 401, (
        f"IS-4R2S4: a notification signed with the retired secret returned "
        f"{rejected.status_code}, expected 401."
    )
    still_pending = billing_client.get(f"/credit-purchases/{after['purchase_id']}", params=account)
    assert still_pending.status_code == 200
    assert still_pending.json()["status"] == "pending", (
        "IS-4R2S4: the retired signing secret must not pay a purchase."
    )
    # And unresolved purchases remain available for trusted reconciliation.
    reconciled = billing_client.post(
        f"/credit-purchases/{unresolved['purchase_id']}/reconcile",
        headers=same_origin, json=account,
    )
    assert reconciled.status_code == 200, (
        f"IS-4R2S4: reconciling a purchase left pending before rotation returned "
        f"{reconciled.status_code}, expected 200."
    )
    paid = billing_client.get(f"/credit-purchases/{unresolved['purchase_id']}", params=account)
    assert paid.json()["status"] == "paid"
    assert retired_credential not in provider.credentials_used, (
        "IS-4R2S4: UAD used the retired credential after rotation."
    )
    # And rotation evidence does not contain either secret value.
    logged = "\n".join(
        f"{record.getMessage()} {record.__dict__}" for record in caplog.records
    )
    stored = _store_dump()
    leaked = sorted(
        f"{where}: {label}"
        for where, text in (("logs", logged), ("customer store", stored))
        for label, value in zip(
            ("retired credential", "retired signing secret",
             "replacement credential", "replacement signing secret"),
            secrets_under_test,
        )
        if value in text
    )
    assert leaked == [], f"IS-4R2S4: rotation evidence contains secret values: {leaked}."
