"""IS-4R2S3: test and production payment credentials are never substituted.

Scenario (features/information-security/IS-4-...feature, @IS-4R2S3):
  Given a payment operation is configured for one environment
  When its provider credentials are selected
  Then credentials from another environment are not substituted as a fallback
  And a configuration mismatch prevents the affected payment operation
  And the diagnostic does not disclose credential values

Derived from ADR-0024 (accepted 2026-12-10):
  * Rule 5: UAD_PAYMENT_ENVIRONMENT is `sandbox` or `production` and selects
    which credentials are valid.
  * Rule 6: if a setting is inconsistent with UAD_PAYMENT_ENVIRONMENT,
    payment operations return HTTP 503 and do not fall back to another
    environment's credentials. Diagnostics name the setting, never its value.

How the Given is modelled. UAD has no settings loader yet. Today the
provider credentials live in the configured provider adapter
(entry._checkout_provider), which declares the environment its credentials
belong to in `merchant_environment` (as in IS-3 and IS-4R2S1). The test sets
UAD_PAYMENT_ENVIRONMENT before the application starts, so the check passes
whether UAD reads it at startup (ADR-0024 rule 4) or per request. The
adapter holds a unique synthetic credential created for this test, never a
real one.

Expected results (stated here, not taken from the code's output):
  * Mismatch (configured production with a sandbox adapter, and configured
    sandbox with a production adapter): starting a checkout returns 503; the
    adapter is never asked to create a checkout; no purchase is recorded;
    the credential appears in neither the response nor the logs; and the
    response detail or a log record names UAD_PAYMENT_ENVIRONMENT.
  * Control (configured sandbox with a sandbox adapter): checkout starts
    (201). This proves the mismatch cases fail for the mismatch alone.

Deliberately left open (not tested here):
  * A missing UAD_PAYMENT_ENVIRONMENT. ADR-0024 rule 6 says it fails closed,
    but every existing payment test runs without the setting, so enforcing it
    needs a fixture decision first.
  * Notifications for another environment. A verified capture whose
    merchant_environment differs from the purchase is already held for
    reconciliation and never credited (IS-3R2).
  * Which loader reads the payment settings (ADR-0024 rule 4; IS-8R2).

All data is temporary. Only external identity and the provider are
substituted.
"""

import logging
import secrets as secret_values

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


PROVIDER_ORIGIN = "https://payments.example.test"
SETTING = "UAD_PAYMENT_ENVIRONMENT"


class EnvironmentBoundProvider:
    """A configured adapter whose credential belongs to one environment."""

    allowed_checkout_origins = (PROVIDER_ORIGIN,)

    def __init__(self, environment, credential):
        self.merchant_environment = environment
        self.merchant_account_id = f"is4-r2s3-{environment}-merchant"
        self.api_credential = credential
        self.created = 0

    def create_checkout(self, **terms):
        self.created += 1
        return {
            "checkout_id": f"checkout-is4-r2s3-{self.created}",
            "checkout_url": f"{PROVIDER_ORIGIN}/checkout/is4-r2s3-{self.created}",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    def verify_notification(self, *, raw_body, signature):
        raise ValueError("not used by this test")

    def verify_payment(self, *, checkout_id):
        raise ValueError("not used by this test")


@pytest.fixture
def configured_environment(request, monkeypatch):
    """Given a payment operation is configured for one environment.

    Requested before billing_client so the setting exists when UAD starts.
    """
    monkeypatch.setenv(SETTING, request.param)
    monkeypatch.setenv("UAD_PAYMENT_MERCHANT_ACCOUNT_ID", f"is4-r2s3-{request.param}-merchant")
    return request.param


def _recorded_purchases():
    with CustomerValidationStore().connection() as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='credit_purchases'"
        ).fetchone()
        if exists is None:
            return 0
        return db.execute("SELECT COUNT(*) FROM credit_purchases").fetchone()[0]


def _start_checkout(client, key):
    origin = str(client.base_url).rstrip("/")
    same_origin = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}
    account = {"customer_account_id": ACCOUNT_ID}
    quote = client.post("/credit-quotes", headers=same_origin, json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert quote.status_code == 201, f"SETUP: quote returned HTTP {quote.status_code}."
    quote_id = quote.json()["quote_id"]
    accepted = client.post(f"/credit-quotes/{quote_id}/accept", headers=same_origin, json=account)
    assert accepted.status_code == 200, f"SETUP: acceptance returned HTTP {accepted.status_code}."
    return client.post(
        "/credit-checkouts",
        headers=dict(same_origin, **{"Idempotency-Key": key}),
        json={"customer_account_id": ACCOUNT_ID, "quote_id": quote_id},
    )


@pytest.mark.parametrize(
    ("configured_environment", "credential_environment"),
    [("production", "sandbox"), ("sandbox", "production")],
    indirect=["configured_environment"],
    ids=["production-configured-sandbox-credentials", "sandbox-configured-production-credentials"],
)
def test_is_4_r2_s3_mismatched_credentials_prevent_the_payment_operation(
    configured_environment, credential_environment, billing_client, monkeypatch, caplog,
):
    from app.api import customer_validation_entry as entry

    # When its provider credentials are selected, they belong to another environment.
    credential = f"is4-r2s3-{credential_environment}-credential-" + secret_values.token_hex(16)
    provider = EnvironmentBoundProvider(credential_environment, credential)
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    caplog.set_level(logging.DEBUG)

    response = _start_checkout(billing_client, f"is4-r2s3-{configured_environment}")

    # Then credentials from another environment are not substituted as a fallback,
    assert provider.created == 0, (
        f"IS-4R2S3: UAD is configured for {configured_environment} but used "
        f"{credential_environment} credentials to create a checkout."
    )
    # and the configuration mismatch prevents the affected payment operation.
    assert response.status_code == 503, (
        f"IS-4R2S3: expected HTTP 503 for a {configured_environment}/"
        f"{credential_environment} mismatch, got {response.status_code}."
    )
    assert _recorded_purchases() == 0, "IS-4R2S3: a prevented checkout must not record a purchase."
    # And the diagnostic does not disclose credential values,
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert credential not in response.text and credential not in str(response.headers)
    assert credential not in logged
    # while naming the setting that is inconsistent (ADR-0024 rule 6).
    assert SETTING in response.text or SETTING in logged, (
        f"IS-4R2S3: the diagnostic must name {SETTING} without its value."
    )


@pytest.mark.parametrize("configured_environment", ["sandbox"], indirect=True)
def test_is_4_r2_s3_matching_credentials_start_the_payment_operation(
    configured_environment, billing_client, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    credential = "is4-r2s3-sandbox-credential-" + secret_values.token_hex(16)
    provider = EnvironmentBoundProvider("sandbox", credential)
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()

    response = _start_checkout(billing_client, "is4-r2s3-matching")

    assert response.status_code == 201, (
        f"CONTROL: matching sandbox settings must start checkout; got {response.status_code}."
    )
    assert provider.created == 1
    assert credential not in response.text
