"""IS-4R2S1: provider secrets never reach customer-visible content.

Scenario (features/information-security/IS-4-...feature, @IS-4R2S1):
  Given UAD has a configured provider credential or notification-signing secret
  When it renders a page, returns an API response, or serves client assets
  Then the secret is absent from that content
  And customer-visible configuration contains no privileged provider credential

References IS-4R1S1, IS-4R1S2, IS-2R3S1, IS-3R1S1, IS-3R1S3, IT-78 and
ADR-0023. The feature selects no secret-management product, and UAD has no
named provider-credential settings yet. So the Given is modelled where UAD
holds provider configuration today: the configured provider adapter
(entry._checkout_provider). It carries a privileged API credential and a
notification-signing secret as attributes. Both are unique synthetic
sentinels created for this test, never real credentials. To model a careless
adapter, its exceptions and its checkout result also carry the secrets.

Customer-visible content examined, all requested by the authorized billing
administrator of the test account:
  * Pages: /, /validation/, /credit-packages, purchase status, receipt.
  * API responses: /health, /configuration/experience, /account/context,
    quote create, accept and read, checkout start, purchase read, payment
    notification (accepted, rejected and adapter outage), reconciliation
    during an adapter outage, checkout start when the adapter fails, and a
    422 rejection.
  * Client assets: every file under site/assets/js and site/assets/css.

Expected results (stated here, not taken from the code's output):
  * Neither secret appears anywhere in any of that content (body or headers).
  * Customer-visible configuration (/configuration/experience,
    /account/context) contains no key whose name marks a privileged provider
    credential (secret, api_key, signing, private_key, password, token).
  * The checkout URL handed to the customer is the provider-hosted URL.

Decisions deliberately left open: whether UAD must defend against an
adapter that embeds its own credential inside the checkout URL (that needs a
contract for how an adapter declares its privileged values), how secrets are
loaded (IS-4R2S2), the environment separation of credentials (IS-4R2S3), and logs (IS-4R3S1).

All data is temporary. Only external identity and the provider are
substituted.
"""

import json
import re
import secrets as secret_values

from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


PROVIDER_ORIGIN = "https://payments.example.test"
MERCHANT_ACCOUNT_ID = "is4-r2s1-provider-merchant"
NOTIFICATION_SIGNATURE = "synthetic-verified-is4-r2s1"
PRIVILEGED_KEY_NAME = re.compile(
    r"secret|api[_-]?key|signing|private[_-]?key|password|token", re.IGNORECASE,
)


class SecretHoldingProvider:
    """A configured adapter that holds privileged credentials."""

    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = (PROVIDER_ORIGIN,)

    def __init__(self, api_credential, signing_secret):
        self.api_credential = api_credential
        self.notification_signing_secret = signing_secret
        self.fail = False
        self.created = 0

    def _failure(self):
        return RuntimeError(
            f"provider failed api_key={self.api_credential} "
            f"signing_secret={self.notification_signing_secret}"
        )

    def create_checkout(self, **terms):
        if self.fail:
            raise self._failure()
        self.created += 1
        return {
            "checkout_id": f"checkout-is4-r2s1-{self.created}",
            "checkout_url": f"{PROVIDER_ORIGIN}/checkout/is4-r2s1-{self.created}",
            # A careless adapter also returns its credential beside the URL.
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
            "api_key": self.api_credential,
        }

    def verify_notification(self, *, raw_body, signature):
        if self.fail:
            raise self._failure()
        if signature != NOTIFICATION_SIGNATURE:
            raise ValueError(f"bad signature; expected key {self.notification_signing_secret}")
        return json.loads(raw_body)

    def verify_payment(self, *, checkout_id):
        raise self._failure()


def test_is_4_r2_s1_keep_provider_secrets_out_of_customer_visible_content(
    billing_client, monkeypatch,
):
    from app import main
    from app.api import customer_validation_entry as entry

    # Given UAD has a configured provider credential and signing secret.
    api_credential = "is4-r2s1-api-credential-" + secret_values.token_hex(16)
    signing_secret = "is4-r2s1-signing-secret-" + secret_values.token_hex(16)
    provider = SecretHoldingProvider(api_credential, signing_secret)
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    origin = str(billing_client.base_url).rstrip("/")
    same_origin = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}
    seen = {}

    def keep(name, response, expected_status):
        assert response.status_code == expected_status, (
            f"SETUP: {name} returned HTTP {response.status_code}, expected {expected_status}."
        )
        seen[name] = response
        return response

    # When it renders pages, returns API responses and serves client assets.
    keep("home page", billing_client.get("/"), 200)
    keep("validation page", billing_client.get("/validation/"), 200)
    keep("credit packages page", billing_client.get("/credit-packages", params=account), 200)
    keep("health", billing_client.get("/health"), 200)
    experience = keep("experience configuration",
                      billing_client.get("/configuration/experience"), 200)
    context = keep("account context", billing_client.get("/account/context"), 200)
    quote = keep("quote", billing_client.post("/credit-quotes", headers=same_origin, json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    }), 201).json()
    accepted = keep("quote acceptance", billing_client.post(
        f"/credit-quotes/{quote['quote_id']}/accept", headers=same_origin, json=account,
    ), 200).json()
    keep("quote read", billing_client.get(
        f"/credit-quotes/{quote['quote_id']}", params=account), 200)
    keep("validation error", billing_client.post("/credit-quotes", headers=same_origin, json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100", "unexpected": 1,
    }), 422)
    checkout = keep("checkout start", billing_client.post("/credit-checkouts",
        headers=dict(same_origin, **{"Idempotency-Key": "is4-r2s1-checkout"}),
        json={"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]}), 201).json()
    purchase_url = f"/credit-purchases/{checkout['purchase_id']}"
    keep("pending purchase", billing_client.get(purchase_url, params=account), 200)

    capture = {
        "event_id": "capture-is4-r2s1",
        "payment_id": "captured-payment-is4-r2s1",
        "status": "captured",
        "purchase_id": checkout["purchase_id"],
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        "amount_cents": accepted["price_cents"],
        "currency": accepted["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    body = json.dumps(capture)
    json_headers = {"Content-Type": "application/json"}
    keep("rejected notification", billing_client.post("/payment-notifications", content=body,
        headers=dict(json_headers, **{"Payment-Signature": "wrong-signature"})), 401)
    keep("accepted notification", billing_client.post("/payment-notifications", content=body,
        headers=dict(json_headers, **{"Payment-Signature": NOTIFICATION_SIGNATURE})), 200)
    keep("paid purchase", billing_client.get(purchase_url, params=account), 200)
    keep("purchase status page", billing_client.get(purchase_url + "/status", params=account), 200)
    keep("receipt page", billing_client.get(purchase_url + "/receipt", params=account), 200)

    # Adapter failures carry the secrets in their exception text.
    provider.fail = True
    keep("notification during adapter outage", billing_client.post(
        "/payment-notifications", content=body,
        headers=dict(json_headers, **{"Payment-Signature": NOTIFICATION_SIGNATURE})), 503)
    second = keep("second quote", billing_client.post("/credit-quotes", headers=same_origin, json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500",
    }), 201).json()
    keep("second acceptance", billing_client.post(
        f"/credit-quotes/{second['quote_id']}/accept", headers=same_origin, json=account), 200)
    with TestClient(main.app, follow_redirects=False, raise_server_exceptions=False) as client:
        failed = client.post("/credit-checkouts",
            headers=dict(same_origin, **{"Idempotency-Key": "is4-r2s1-failed-checkout"}),
            json={"customer_account_id": ACCOUNT_ID, "quote_id": second["quote_id"]})
    assert failed.status_code >= 500, "SETUP: the failing adapter must not start a checkout."
    seen["checkout start during adapter failure"] = failed
    third = keep("third quote", billing_client.post("/credit-quotes", headers=same_origin, json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-1000",
    }), 201).json()
    keep("third acceptance", billing_client.post(
        f"/credit-quotes/{third['quote_id']}/accept", headers=same_origin, json=account), 200)
    provider.fail = False
    third_checkout = keep("third checkout", billing_client.post("/credit-checkouts",
        headers=dict(same_origin, **{"Idempotency-Key": "is4-r2s1-third"}),
        json={"customer_account_id": ACCOUNT_ID, "quote_id": third["quote_id"]}), 201).json()
    keep("reconciliation during adapter outage", billing_client.post(
        f"/credit-purchases/{third_checkout['purchase_id']}/reconcile",
        headers=same_origin, json=account), 503)

    assets = sorted(
        path for folder in ("js", "css")
        for path in (main.SITE_DIRECTORY / "assets" / folder).glob("*")
        if path.is_file()
    )
    assert assets, "SETUP: client assets must be found."
    for path in assets:
        relative = path.relative_to(main.SITE_DIRECTORY).as_posix()
        keep(f"client asset /{relative}", billing_client.get(f"/{relative}"), 200)

    # Then the secret is absent from that content.
    exposed = sorted(
        name for name, response in seen.items()
        if any(secret in response.text or secret in str(response.headers)
               for secret in (api_credential, signing_secret))
    )
    assert exposed == [], (
        "IS-4R2S1: provider secrets must not appear in customer-visible content; "
        f"found in {exposed}."
    )
    # And customer-visible configuration contains no privileged credential.

    def privileged_keys(value, path=""):
        if isinstance(value, dict):
            found = [f"{path}.{key}" for key in value if PRIVILEGED_KEY_NAME.search(str(key))]
            for key, item in value.items():
                found.extend(privileged_keys(item, f"{path}.{key}"))
            return found
        if isinstance(value, list):
            return [key for item in value for key in privileged_keys(item, path)]
        return []

    assert privileged_keys(experience.json()) == []
    assert privileged_keys(context.json()) == []
    assert checkout["checkout_url"].startswith(f"{PROVIDER_ORIGIN}/checkout/")
