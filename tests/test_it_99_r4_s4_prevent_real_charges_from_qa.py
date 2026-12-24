"""QA checkout readiness with synthetic credentials and no provider traffic."""
import json
import socket

import httpx
import pytest
from fastapi import FastAPI

from app import main
from app.adapters.stripe_checkout import _StripeCheckout, StripeSandboxCheckout


@pytest.mark.parametrize("defect", ["live-key", "production-price", "production-mode-and-key"])
def test_prevent_real_charges_from_qa(defect, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Checkout readiness must not contact Stripe")

    # Exercise deployment policy independently of the pytest live-traffic guard.
    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(offline))
    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.delenv("UAD_PAYMENT_PRICE_MAP", raising=False)
    settings = {
        "UAD_PAYMENT_PROVIDER": "stripe",
        "UAD_PAYMENT_ENVIRONMENT": "sandbox",
        "UAD_PAYMENT_MERCHANT_ACCOUNT_ID": "acct_synthetic",
        "UAD_PAYMENT_PROVIDER_API_KEY": "sk_test_synthetic",
        "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET": "whsec_synthetic",
        "UAD_PAYMENT_SUCCESS_URL": "https://dynamicontology.com/uad-qa/credit-packages?checkout=success",
        "UAD_PAYMENT_CANCEL_URL": "https://dynamicontology.com/uad-qa/credit-packages?checkout=cancel",
        "WORKOS_API_KEY": "sk_test_synthetic",
        "WORKOS_CLIENT_ID": "client_synthetic",
        "WORKOS_COOKIE_PASSWORD": "A" * 43 + "=",
        "WORKOS_REDIRECT_URI": "https://dynamicontology.com/uad-qa/auth/callback",
    }

    def readiness():
        # The startup loader consumes secrets, so supply a fresh snapshot each time.
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        app = FastAPI()
        with main._active_credentials(app):
            return app.state._configured_checkout, app.state._checkout_error_setting

    adapter, problem = readiness()
    assert isinstance(adapter, StripeSandboxCheckout) and problem is None

    if defect == "production-price":
        # Only the production adapter uses a Stripe price map. Sandbox uses inline prices.
        settings["UAD_PAYMENT_PRICE_MAP"] = json.dumps({"uad-credits-500": "price_synthetic"})
    else:
        settings["UAD_PAYMENT_PROVIDER_API_KEY"] = "sk_live_synthetic"
        if defect == "production-mode-and-key":
            settings["UAD_PAYMENT_ENVIRONMENT"] = "production"

    adapter, problem = readiness()
    assert adapter is None, f"QA enabled checkout with {defect}"
    assert problem in {"UAD_PAYMENT_PROVIDER_API_KEY", "UAD_PAYMENT_ENVIRONMENT", "UAD_PAYMENT_PRICE_MAP"}