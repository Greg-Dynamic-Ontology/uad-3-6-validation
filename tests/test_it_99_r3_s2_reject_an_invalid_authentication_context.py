"""IT-99R3S2. Synthetic WorkOS codes are redeemable only by their issuing client."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.railway_routing import create_router
from tests.test_it_67_r1_s1_offer_approved_credit_packages import IDENTITY_ID, billing_client


ORIGIN = "https://dynamicontology.com"
CLIENTS = {"/uad": "client_synthetic_production", "/uad-qa": "client_synthetic_staging"}


def memberships():
    with CustomerValidationStore().connection() as db:
        return sorted(tuple(row) for row in db.execute("SELECT * FROM entry_memberships"))


@pytest.mark.parametrize("base,case", [
    ("/uad", "staging-code"),
    ("/uad-qa", "production-code"),
    ("/uad", "foreign-state"),
    ("/uad-qa", "consumed-state"),
    ("/uad", "outside-base"),
])
def test_reject_an_invalid_authentication_context(base, case, billing_client, monkeypatch):
    peer = "/uad-qa" if base == "/uad" else "/uad"
    before = memberships()
    assert before
    exchanges = []
    states = {}

    def provider(*, client_id, api_key):
        def authorize(*, provider, redirect_uri, state):
            states[client_id] = state
            return "https://auth.example.test/authorize"

        def exchange(*, code):
            exchanges.append((client_id, code))
            if code != "code-" + client_id:
                raise ValueError("Code belongs to another synthetic client")
            return SimpleNamespace(
                user=SimpleNamespace(to_dict=lambda: dict(id=IDENTITY_ID, email_verified=True,
                                                          email="billing@example.test")),
                impersonator=None, access_token="synthetic-access", refresh_token="synthetic-refresh",
            )

        return SimpleNamespace(user_management=SimpleNamespace(
            get_authorization_url=authorize, authenticate_with_code=exchange))

    monkeypatch.setattr(main, "WorkOSClient", provider)
    gateway = create_router(production=billing_client.app, qa=billing_client.app,
                            website=PlainTextResponse("Website", status_code=404))
    client = TestClient(gateway, base_url=ORIGIN, follow_redirects=False)

    def start(root, destination):
        client.app_state.update(shared_deployment=True, service_credentials=dict(
            WORKOS_API_KEY="sk_test_synthetic_it99", WORKOS_CLIENT_ID=CLIENTS[root],
            WORKOS_COOKIE_PASSWORD="A" * 43 + "=", WORKOS_REDIRECT_URI=ORIGIN + root + "/auth/callback"))
        return client.get(root + "/login", params={"return_to": destination})

    if case == "outside-base":
        result = start(base, peer + "/credit-packages")
        assert not states
    else:
        if case == "foreign-state":
            assert start(peer, peer + "/credit-packages").status_code == 303
        assert start(base, base + "/credit-packages").status_code == 303
        state = states[CLIENTS[peer if case == "foreign-state" else base]]
        code = "code-" + CLIENTS[peer if case.endswith("-code") else base]
        callback = base + "/auth/callback"
        if case == "consumed-state":
            valid = client.get(callback, params=dict(code=code, state=state))
            assert valid.status_code == 303 and valid.cookies.get(main.session_cookie_name(base))
            client.cookies.delete(main.session_cookie_name(base))
            exchanges.clear()
        result = client.get(callback, params=dict(code=code, state=state))

    assert result.status_code in (400, 401, 403)
    assert "location" not in result.headers
    assert main.session_cookie_name(base) not in result.cookies
    assert main.session_cookie_name(base) not in client.cookies
    assert memberships() == before
    if case.endswith("-code"):
        assert exchanges == [(CLIENTS[base], code)]
    else:
        assert not exchanges