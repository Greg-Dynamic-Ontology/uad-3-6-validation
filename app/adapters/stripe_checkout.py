"""Hosted Stripe Checkout for explicitly configured sandbox accounts."""
import hashlib
import hmac
import json

import re
from contextlib import contextmanager
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from app.core.service_credentials import MERCHANT_SETTING, PAYMENT_ENVIRONMENT_SETTING, PAYMENT_KEY, SIGNING_SECRET


def _return_url(credentials, setting):
    value = credentials.get(setting, "")
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname and url.username is None
                and url.port in (None, 443) and "\\" not in value
                and not any(c.isspace() or ord(c) < 32 for c in value)):
            return value
    except ValueError:
        pass
    return None


def configured_checkout(credentials):
    """Return the startup adapter or the name of the first invalid setting."""
    if credentials.get("UAD_PAYMENT_PROVIDER") != "stripe":
        return None, "UAD_PAYMENT_PROVIDER"
    if credentials.get(PAYMENT_ENVIRONMENT_SETTING) != "sandbox":
        return None, PAYMENT_ENVIRONMENT_SETTING
    if not re.fullmatch(r"sk_test_[a-zA-Z0-9_]+", credentials.get(PAYMENT_KEY, "")):
        return None, PAYMENT_KEY
    if not re.fullmatch(r"acct_[a-zA-Z0-9_]+", credentials.get(MERCHANT_SETTING, "")):
        return None, MERCHANT_SETTING
    success = _return_url(credentials, "UAD_PAYMENT_SUCCESS_URL")
    if not success:
        return None, "UAD_PAYMENT_SUCCESS_URL"
    cancel = _return_url(credentials, "UAD_PAYMENT_CANCEL_URL")
    if not cancel:
        return None, "UAD_PAYMENT_CANCEL_URL"
    return StripeSandboxCheckout(credentials, success, cancel), None


class StripeSandboxCheckout:
    merchant_environment = "sandbox"
    allowed_checkout_origins = ("https://checkout.stripe.com",)

    def __init__(self, credentials, success, cancel):
        self._credentials = credentials
        self.merchant_account_id = credentials[MERCHANT_SETTING]
        self.success_url = success
        self.cancel_url = cancel

    @contextmanager
    def _merchant_client(self, *, require_charges=True):
        with httpx.Client(base_url="https://api.stripe.com", timeout=10, trust_env=False,
                          headers={"Authorization": "Bearer " + self._credentials[PAYMENT_KEY]}) as client:
            account = client.get("/v1/account").raise_for_status().json()
            if (not isinstance(account, dict) or account.get("object") != "account" or account.get("id") != self.merchant_account_id
                    or (require_charges and account.get("charges_enabled") is not True)):
                raise ValueError("Stripe sandbox merchant unavailable")
            yield client, account

    def payout_arrangement(self, destination):
        """Read only the designated default bank for this sandbox merchant."""
        if not re.fullmatch(r"ba_[A-Za-z0-9_]+", destination):
            return None
        with self._merchant_client(require_charges=False) as (_, account):
            currency = account.get("default_currency")
            external = account.get("external_accounts")
            if (account.get("payouts_enabled") is not True
                    or not isinstance(currency, str) or not re.fullmatch("[a-z]{3}", currency)
                    or not isinstance(external, dict) or external.get("object") != "list"
                    or not isinstance(external.get("data"), list)):
                return None
            banks = [bank for bank in external["data"] if isinstance(bank, dict)
                     and bank.get("currency") == currency and bank.get("default_for_currency") is True]
            if (len(banks) != 1 or banks[0].get("object") != "bank_account"
                    or banks[0].get("id") != destination or banks[0].get("status") != "verified"):
                return None
        return dict(provider="stripe", merchant_environment=self.merchant_environment,
                    merchant_account_id=self.merchant_account_id, destination_id=destination,
                    currency=currency.upper(), status="confirmed",
                    confirmed_at=datetime.now(timezone.utc).isoformat())

    def create_checkout(self, *, purchase_id, price_cents, currency, **terms):
        form = {
            "mode": "payment", "client_reference_id": purchase_id,
            "success_url": self.success_url, "cancel_url": self.cancel_url,
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][unit_amount]": str(price_cents),
            "line_items[0][price_data][currency]": currency.lower(),
            "line_items[0][price_data][product_data][name]":
                f"{terms['quantity']} UAD validation credits",
        }
        for field in ("quote_id", "package_id", "quantity", "catalog_version"):
            form[f"metadata[{field}]"] = str(terms[field])
        with self._merchant_client() as (client, _):
            session = client.post("/v1/checkout/sessions", data=form, headers={
                "Idempotency-Key": f"uad-checkout-{purchase_id}",
            }).raise_for_status().json()
        expected = {
            "object": "checkout.session", "client_reference_id": purchase_id,
            "mode": "payment", "status": "open", "payment_status": "unpaid",
            "amount_total": price_cents, "currency": currency.lower(),
        }
        if (session.get("livemode") is not False or not session.get("id", "").startswith("cs_test_")
                or any(session.get(k) != v for k, v in expected.items())):
            raise ValueError("Unexpected Stripe sandbox checkout")
        return {"checkout_id": session["id"], "checkout_url": session.get("url")}

    notification_header = "Stripe-Signature"

    def verify_notification(self, *, raw_body, signature):
        """Authenticate the exact bytes before decoding any event fields."""
        parts = [part.strip().partition("=") for part in signature.split(",")]
        times = [value for key, _, value in parts if key == "t"]
        if (len(times) != 1 or not times[0].isascii() or not times[0].isdigit()
                or abs(time.time() - int(times[0])) > 300):
            raise ValueError("Invalid Stripe timestamp")
        signed = times[0].encode("ascii") + b"." + raw_body
        digest = hmac.new(self._credentials[SIGNING_SECRET].encode(), signed,
                          hashlib.sha256).hexdigest()
        if not any(value.isascii() and hmac.compare_digest(value, digest)
                   for key, _, value in parts if key == "v1"):
            raise ValueError("Invalid Stripe signature")

        event = json.loads(raw_body)
        if (not isinstance(event, dict) or event.get("object") != "event"
                or event.get("type") not in ("checkout.session.completed", "payout.reconciliation_completed",
                                             "payout.updated", "payout.failed")
                or event.get("livemode") is not False
                or event.get("account", self.merchant_account_id) != self.merchant_account_id
                or not isinstance(event.get("data"), dict)):
            raise ValueError("Unexpected Stripe event")
        event_id = event.get("id")
        if not isinstance(event_id, str) or not event_id.startswith("evt_"):
            raise ValueError("Missing Stripe event reference")
        if event["type"].startswith("payout."):
            payout = event["data"].get("object")
            if (not isinstance(payout, dict) or payout.get("object") != "payout"
                    or payout.get("automatic") is not True or payout.get("livemode") is not False
                    or type(payout.get("amount")) is not int or payout["amount"] <= 0
                    or not isinstance(payout.get("id"), str) or not payout["id"].startswith("po_")
                    or not isinstance(payout.get("destination"), str)
                    or not isinstance(payout.get("currency"), str)):
                raise ValueError("Invalid automatic payout")
            details = {}
            if event["type"] == "payout.updated":
                previous = event["data"].get("previous_attributes") or {}
                old = previous.get("arrival_date") if isinstance(previous, dict) else None
                arrival = payout.get("arrival_date")
                if (payout.get("status") not in ("pending", "in_transit")
                        or type(old) is not int or type(arrival) is not int or arrival <= old):
                    return {"event_type": "payout.unchanged"}
                details.update(previous_arrival_date=old, arrival_date=arrival)
            elif event["type"] == "payout.failed":
                if payout.get("status") != "failed":
                    raise ValueError("Inconsistent payout failure")
                code = payout.get("failure_code")
                if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,80}", code):
                    details["failure_code"] = code
            elif payout.get("status") != "paid" or payout.get("reconciliation_status") != "completed":
                raise ValueError("Incomplete payout reconciliation")
            return dict(**details, event_type=event["type"], event_id=event_id, payout_id=payout["id"],
                        merchant_environment=self.merchant_environment,
                        merchant_account_id=self.merchant_account_id, provider="stripe",
                        destination_id=payout["destination"], currency=payout["currency"].upper(),
                        payout_cents=payout["amount"], payout_status=payout["status"])
        return self._capture(event["data"].get("object"), event_id)

    def payout_transactions(self, payout):
        params = {"payout": payout["payout_id"], "limit": 100}
        rows = {}
        with self._merchant_client(require_charges=False) as (client, _):
            while True:
                page = client.get("/v1/balance_transactions", params=params).raise_for_status().json()
                if (not isinstance(page, dict) or page.get("object") != "list"
                        or type(page.get("has_more")) is not bool
                        or not isinstance(page.get("data"), list) or not page["data"]):
                    raise ValueError("Incomplete payout page")
                for row in page["data"]:
                    if (not isinstance(row, dict) or row.get("object") != "balance_transaction"
                            or not isinstance(row.get("id"), str) or not row["id"].startswith("txn_")
                            or row["id"] in rows or not isinstance(row.get("type"), str)
                            or not isinstance(row.get("source"), (str, type(None)))
                            or row.get("currency") != payout["currency"].lower()
                            or any(type(row.get(k)) is not int for k in ("amount", "fee", "net"))
                            or row["net"] != row["amount"] - row["fee"]):
                        raise ValueError("Invalid payout transaction")
                    rows[row["id"]] = {k: row.get(k) for k in
                                       ("id", "type", "source", "amount", "fee", "net")}
                if not page["has_more"]:
                    return [rows[key] for key in sorted(rows)]
                params["starting_after"] = page["data"][-1]["id"]

    def verify_payment(self, *, checkout_id):
        """Read the recorded checkout without creating another payment."""
        if not re.fullmatch(r"cs_test_[a-zA-Z0-9_]+", checkout_id):
            raise ValueError("Invalid sandbox checkout reference")
        with self._merchant_client() as (client, _):
            session = client.get(
                f"/v1/checkout/sessions/{checkout_id}",
                params={"expand[]": "payment_intent.latest_charge.balance_transaction"},
            ).raise_for_status().json()
        if (not isinstance(session, dict) or session.get("id") != checkout_id
                or session.get("object") != "checkout.session"
                or session.get("livemode") is not False or session.get("mode") != "payment"):
            raise ValueError("Unexpected checkout lookup response")
        if session.get("payment_status") == "unpaid":
            status = "canceled" if session.get("status") == "expired" else "pending"
            return dict(checkout_id=checkout_id, status=status)
        # Retrieval has no webhook event ID. Use a stable local evidence reference.
        intent = session.get("payment_intent")
        if isinstance(intent, dict):
            if (intent.get("object") != "payment_intent" or intent.get("livemode") is not False
                    or intent.get("status") != "succeeded"
                    or intent.get("amount_received") != session.get("amount_total")
                    or intent.get("currency") != session.get("currency")):
                raise ValueError("Inconsistent Stripe payment intent")
            session = {**session, "payment_intent": intent.get("id")}
        payment = self._capture(session, f"lookup:{checkout_id}")
        if isinstance(intent, dict):
            settlement = self._settlement(intent.get("latest_charge"), payment)
            if settlement is not None:
                payment["merchant_settlement"] = settlement
        return payment

    @staticmethod
    def _settlement(charge, payment):
        """A balance transaction may arrive later. Never estimate a missing fee."""
        if not isinstance(charge, dict):
            return None
        transaction = charge.get("balance_transaction")
        if not isinstance(transaction, dict):
            return None
        gross = payment["amount_cents"]
        currency = payment["currency"].lower()
        charge_id = charge.get("id")
        if (charge.get("object") != "charge" or not isinstance(charge_id, str)
                or not charge_id.startswith("ch_") or charge.get("livemode") is not False
                or charge.get("payment_intent") != payment["payment_id"]
                or charge.get("captured") is not True or charge.get("paid") is not True
                or charge.get("amount_captured") != gross or charge.get("currency") != currency):
            raise ValueError("Unmatched Stripe charge")
        transaction_id = transaction.get("id")
        if (transaction.get("object") != "balance_transaction"
                or not isinstance(transaction_id, str) or not transaction_id.startswith("txn_")
                or transaction.get("type") != "charge" or transaction.get("source") != charge_id
                or transaction.get("currency") != currency
                or any(type(transaction.get(k)) is not int for k in ("amount", "fee", "net"))
                or transaction["amount"] != gross or transaction["fee"] < 0
                or transaction["net"] != gross - transaction["fee"]):
            raise ValueError("Inconsistent Stripe balance transaction")
        return dict(payment_id=payment["payment_id"], charge_id=charge_id,
                    balance_transaction_id=transaction_id, currency=payment["currency"],
                    gross_cents=gross, fee_cents=transaction["fee"], net_cents=transaction["net"])

    def _capture(self, session, event_id):
        if (not isinstance(session, dict) or session.get("object") != "checkout.session"
                or session.get("livemode") is not False or session.get("mode") != "payment"
                or session.get("status") != "complete" or session.get("payment_status") != "paid"
                or type(session.get("amount_total")) is not int or session["amount_total"] <= 0
                or not isinstance(session.get("currency"), str)
                or not isinstance(session.get("metadata"), dict)):
            raise ValueError("Expected paid sandbox checkout")
        for value, prefix in ((session.get("id"), "cs_test_"),
                              (session.get("payment_intent"), "pi_"),
                              (session.get("client_reference_id"), "")):
            if not isinstance(value, str) or not value.startswith(prefix) or not value.strip():
                raise ValueError("Missing Stripe reference")
        return dict(event_id=event_id, payment_id=session["payment_intent"],
                    status="captured", purchase_id=session["client_reference_id"],
                    checkout_id=session["id"], amount_cents=session["amount_total"],
                    currency=session["currency"].upper(), merchant_environment=self.merchant_environment,
                    merchant_account_id=self.merchant_account_id, metadata=session["metadata"])
