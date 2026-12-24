"""IT-99R3S1. Exercise UAD's mounted sign-in routes with a synthetic AuthKit client."""
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urljoin

import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from app import main
from app.railway_routing import create_router
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, IDENTITY_ID, billing_client


ORIGIN = "https://dynamicontology.com"


@pytest.mark.parametrize("base,client_id", [
    ("/uad", "client_synthetic_production"),
    ("/uad-qa", "client_synthetic_staging"),
], ids=["production", "qa"])
def test_complete_sign_in_with_the_registered_callback(base, client_id, billing_client, monkeypatch):
    callback = ORIGIN + base + "/auth/callback"
    destination = base + "/credit-packages?customer_account_id=" + ACCOUNT_ID
    credentials = dict(WORKOS_CLIENT_ID=client_id, WORKOS_REDIRECT_URI=callback,
                       WORKOS_API_KEY="sk_test_synthetic_it99", WORKOS_COOKIE_PASSWORD="A" * 43 + "=")
    factory = Mock()
    hosted = factory.return_value.user_management
    hosted.get_authorization_url.return_value = "https://auth.example.test/authorize"
    hosted.authenticate_with_code.return_value = SimpleNamespace(
        user=SimpleNamespace(to_dict=lambda: {"id": IDENTITY_ID, "email_verified": True,
                                             "email": "billing@example.test"}),
        impersonator=None, access_token="synthetic-access", refresh_token="synthetic-refresh",
    )
    monkeypatch.setattr(main, "WorkOSClient", factory)
    other = PlainTextResponse("Wrong deployment", status_code=421)
    gateway = create_router(production=billing_client.app if base == "/uad" else other,
                            qa=billing_client.app if base == "/uad-qa" else other, website=other)
    client = TestClient(gateway, base_url=ORIGIN, follow_redirects=False)
    client.app_state.update(service_credentials=credentials, shared_deployment=True)
    start = client.get(base + "/login", params={"return_to": destination})
    assert start.status_code == 303
    assert start.headers["location"] == hosted.get_authorization_url.return_value
    assert factory.call_args.kwargs["client_id"] == client_id
    request = hosted.get_authorization_url.call_args.kwargs
    assert request["provider"] == "authkit"
    assert request["redirect_uri"] == callback
    state = request.get("state")
    assert isinstance(state, str) and state.strip(), "Sign-in must issue single-use state"

    result = client.get(callback, params={"code": "synthetic-code", "state": state})
    assert result.status_code == 303
    assert urljoin(callback, result.headers["location"]) == ORIGIN + destination
    assert result.cookies.get(main.session_cookie_name(base))
    assert factory.call_args.kwargs["client_id"] == client_id
    hosted.authenticate_with_code.assert_called_once_with(code="synthetic-code")

    replay = client.get(callback, params={"code": "different-code", "state": state})
    assert replay.status_code in (400, 401, 403)
    assert main.session_cookie_name(base) not in replay.cookies
    assert hosted.authenticate_with_code.call_count == 1