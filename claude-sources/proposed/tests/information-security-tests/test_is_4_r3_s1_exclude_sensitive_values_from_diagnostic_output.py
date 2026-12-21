"""IS-4R3S1: diagnostic output keeps evidence but never sensitive values.

Scenario Outline (features/information-security/IS-4-...feature, @IS-4R3S1):
  Given a payment operation encounters an error
  When UAD produces <output>
  Then the output excludes provider secrets and raw card credentials
  And it excludes authentication tokens and reusable session credentials
  And it retains safe identifiers sufficient to investigate the operation

  Examples: application logs | customer error messages |
            exception diagnostics | regression evidence

Related: IS-4R1S2 (raw card fields in a 422), IS-4R2S1 (customer-visible
content), IS-3 (notification diagnostics), ADR-0024 rule 6 (diagnostics name
settings, never values).

The Given. The configured provider adapter (entry._checkout_provider) fails
during three payment operations, and its exception text carelessly includes
a synthetic API credential, a synthetic signing secret and a synthetic card
number. Every request also carries a synthetic bearer token and a synthetic
session cookie. All values are unique sentinels created for this test.

  E1  checkout start: create_checkout raises.
  E2  payment notification: verify_notification raises (an outage, not a
      signature failure).
  E3  reconciliation: verify_payment raises.

The outputs, as this test models them:
  * application logs: every log record, formatted with its traceback.
  * customer error messages: each HTTP response body and headers.
  * exception diagnostics: the full traceback, including chained exceptions,
    of any exception that escapes UAD to its server, plus tracebacks attached
    to log records.
  * regression evidence: what a pytest regression report would record for a
    failing test of these operations: the captured logs, the response text
    and any escaped exception's traceback. (ASSUMED model. The regression
    runner's own files are not examined; see "left open".)

Expected results (stated here, not taken from the code's output):
  * No sensitive sentinel appears in the output.
  * Safe identifiers are retained:
      - customer error messages: each failed operation returns a handled
        error response (status 5xx) carrying a `diagnostic_id`;
      - application logs and regression evidence: that same `diagnostic_id`
        appears in a log record, so an operator can find the event;
      - exception diagnostics: no exception escapes UAD, so every failure
        is handled and identified as above.

Deliberately left open: which identifiers beyond `diagnostic_id` (purchase,
checkout, event) each log record must carry; the regression runner's log and
manifest files; and WorkOS sign-in errors (not a payment operation).

All data is temporary. Only external identity and the provider are
substituted.
"""

import json
import logging
import secrets as secret_values
import traceback

import pytest

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


PROVIDER_ORIGIN = "https://payments.example.test"
MERCHANT_ACCOUNT_ID = "is4-r3s1-provider-merchant"
OPERATIONS = ("checkout start", "payment notification", "reconciliation")


class FailingProvider:
    """A configured adapter whose failures echo sensitive values."""

    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = (PROVIDER_ORIGIN,)

    def __init__(self, sensitive):
        self.sensitive = sensitive
        self.fail = False
        self.created = 0

    def _failure(self, operation):
        return RuntimeError(
            f"provider {operation} failed api_key={self.sensitive['provider API credential']} "
            f"signing_secret={self.sensitive['provider signing secret']} "
            f"card={self.sensitive['raw card number']}"
        )

    def create_checkout(self, **terms):
        if self.fail:
            raise self._failure("checkout")
        self.created += 1
        return {
            "checkout_id": f"checkout-is4-r3s1-{self.created}",
            "checkout_url": f"{PROVIDER_ORIGIN}/checkout/is4-r3s1-{self.created}",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    def verify_notification(self, *, raw_body, signature):
        raise self._failure("notification")

    def verify_payment(self, *, checkout_id):
        raise self._failure("verification")


def _formatted_logs(records):
    formatter = logging.Formatter("%(name)s %(levelname)s %(message)s")
    return "\n".join(formatter.format(record) for record in records)


def _run_failing_payment_operations(client, monkeypatch, caplog):
    from app.api import customer_validation_entry as entry

    sensitive = {
        "provider API credential": "is4-r3s1-api-credential-" + secret_values.token_hex(16),
        "provider signing secret": "is4-r3s1-signing-secret-" + secret_values.token_hex(16),
        "raw card number": "4111111111111111",
        "bearer token": "is4-r3s1-bearer-" + secret_values.token_hex(16),
        "session cookie": "is4-r3s1-session-" + secret_values.token_hex(16),
    }
    provider = FailingProvider(sensitive)
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    caplog.set_level(logging.DEBUG)
    client.cookies.set("uad_session", sensitive["session cookie"])
    origin = str(client.base_url).rstrip("/")
    headers = {
        "Origin": origin, "Sec-Fetch-Site": "same-origin",
        "Authorization": f"Bearer {sensitive['bearer token']}",
    }
    account = {"customer_account_id": ACCOUNT_ID}

    def quote_and_accept(package_id):
        quote = client.post("/credit-quotes", headers=headers, json={
            "customer_account_id": ACCOUNT_ID, "package_id": package_id,
        })
        assert quote.status_code == 201, f"SETUP: quote returned HTTP {quote.status_code}."
        accepted = client.post(f"/credit-quotes/{quote.json()['quote_id']}/accept",
                               headers=headers, json=account)
        assert accepted.status_code == 200, f"SETUP: acceptance returned {accepted.status_code}."
        return accepted.json()

    # A purchase with a recorded checkout, for the reconciliation failure (E3).
    recorded_terms = quote_and_accept("uad-credits-100")
    recorded = client.post("/credit-checkouts",
        headers=dict(headers, **{"Idempotency-Key": "is4-r3s1-recorded"}),
        json={"customer_account_id": ACCOUNT_ID, "quote_id": recorded_terms["quote_id"]})
    assert recorded.status_code == 201, f"SETUP: checkout returned {recorded.status_code}."
    recorded = recorded.json()
    failing_terms = quote_and_accept("uad-credits-500")
    caplog.clear()

    # Given a payment operation encounters an error.
    provider.fail = True
    requests = {
        "checkout start": lambda: client.post("/credit-checkouts",
            headers=dict(headers, **{"Idempotency-Key": "is4-r3s1-failing"}),
            json={"customer_account_id": ACCOUNT_ID, "quote_id": failing_terms["quote_id"]}),
        "payment notification": lambda: client.post("/payment-notifications",
            content=json.dumps({"event_id": "is4-r3s1-event"}),
            headers=dict(headers, **{"Content-Type": "application/json",
                                     "Payment-Signature": "is4-r3s1-signature"})),
        "reconciliation": lambda: client.post(
            f"/credit-purchases/{recorded['purchase_id']}/reconcile",
            headers=headers, json=account),
    }
    responses, escaped = {}, {}
    for operation in OPERATIONS:
        try:
            responses[operation] = requests[operation]()
        except Exception as error:  # an exception escaped UAD to its server
            escaped[operation] = "".join(traceback.format_exception(error))
    return sensitive, responses, escaped, list(caplog.records)


def _diagnostic_id(response):
    try:
        return response.json().get("diagnostic_id")
    except (ValueError, AttributeError):
        return None


@pytest.mark.parametrize("output", [
    "application logs", "customer error messages", "exception diagnostics", "regression evidence",
])
def test_is_4_r3_s1_exclude_sensitive_values_from_diagnostic_output(
    output, billing_client, monkeypatch, caplog,
):
    sensitive, responses, escaped, records = _run_failing_payment_operations(
        billing_client, monkeypatch, caplog,
    )
    logs = _formatted_logs(records)
    customer = "\n".join(
        f"{response.status_code} {response.headers} {response.text}"
        for response in responses.values()
    )
    exceptions = "\n".join(escaped.values()) + "\n" + "\n".join(
        logging.Formatter().formatException(record.exc_info)
        for record in records if record.exc_info
    )
    # When UAD produces <output>:
    text = {
        "application logs": logs,
        "customer error messages": customer,
        "exception diagnostics": exceptions,
        "regression evidence": "\n".join((logs, customer, exceptions)),
    }[output]

    # Then the output excludes provider secrets and raw card credentials,
    # and it excludes authentication tokens and reusable session credentials.
    leaked = sorted(name for name, value in sensitive.items() if value in text)
    assert leaked == [], f"IS-4R3S1 [{output}]: sensitive values present: {leaked}."

    # And it retains safe identifiers sufficient to investigate the operation.
    unhandled = sorted(escaped)
    assert unhandled == [], (
        f"IS-4R3S1 [{output}]: failures escaped UAD without a handled, "
        f"identified response: {unhandled}."
    )
    missing = sorted(
        operation for operation in OPERATIONS
        if responses[operation].status_code < 500 or not _diagnostic_id(responses[operation])
    )
    assert missing == [], (
        f"IS-4R3S1 [{output}]: failed operations without a diagnostic_id: {missing}."
    )
    if output in ("application logs", "regression evidence"):
        unlogged = sorted(
            operation for operation in OPERATIONS
            if _diagnostic_id(responses[operation]) not in logs
        )
        assert unlogged == [], (
            f"IS-4R3S1 [{output}]: diagnostic_id not recorded in the logs for: {unlogged}."
        )
