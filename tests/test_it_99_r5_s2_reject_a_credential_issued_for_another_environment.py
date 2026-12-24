"""The server must reject a foreign session even when the browser sends it."""
from base64 import urlsafe_b64encode
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse
from workos.session import unseal_data

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.railway_routing import create_router


ORIGIN = "https://dynamicontology.com"
BASES = {"qa": "/uad-qa", "production": "/uad"}


def snapshot(store):
    with store.connection() as db:
        return tuple(db.iterdump())


@pytest.mark.parametrize("source,target", [
    pytest.param("qa", "production", id="qa-to-production"),
    pytest.param("production", "qa", id="production-to-qa"),
])
def test_reject_a_credential_issued_for_another_environment(source, target, tmp_path, monkeypatch):
    identity = dict(id="shared_identity", email_verified=True, email="tester@example.test")
    stores = {}
    cookies = {}
    clients = {}
    providers = {}

    def provider(*, client_id, api_key):
        return SimpleNamespace(user_management=providers[client_id])

    monkeypatch.setattr(main, "WorkOSClient", provider)
    for env, base in BASES.items():
        store = stores[env] = CustomerValidationStore(tmp_path / f"{env}.sqlite3")
        with store.connection() as db:
            db.execute("INSERT INTO entry_users VALUES ('tester', ?, 'Tester', '12025550123', 1)",
                       (identity["id"],))
            db.execute("INSERT INTO entry_accounts VALUES (?, 'Private fixture', 1)", (env + "-account",))
            db.execute("INSERT INTO entry_memberships VALUES (?, 'tester', 'owner', 1)", (env + "-account",))

        client_id = "client_synthetic_" + env
        sdk = providers[client_id] = Mock()
        sdk.get_authorization_url.return_value = "https://auth.example.test/login"
        sdk.authenticate_with_code.return_value = SimpleNamespace(
            user=SimpleNamespace(to_dict=lambda: identity), impersonator=None,
            access_token="access-" + env, refresh_token="refresh-" + env)

        def load(*, session_data, cookie_password):
            # Use the actual SDK to open the cookie with the server-selected key.
            data = unseal_data(session_data, cookie_password)
            auth = SimpleNamespace(authenticated=True, session_id=data["access_token"], user=data["user"])
            return SimpleNamespace(authenticate=lambda: auth)

        sdk.load_sealed_session.side_effect = load
        other = PlainTextResponse("Wrong deployment", status_code=421)
        gateway = create_router(production=main.app if env == "production" else other,
                                qa=main.app if env == "qa" else other, website=other)
        client = clients[env] = TestClient(gateway, base_url=ORIGIN, follow_redirects=False)
        key = urlsafe_b64encode(env.encode()[:1] * 32).decode()
        client.app_state.update(shared_deployment=True, service_credentials=dict(
            WORKOS_CLIENT_ID=client_id, WORKOS_API_KEY="sk_test_synthetic",
            WORKOS_COOKIE_PASSWORD=key, WORKOS_REDIRECT_URI=ORIGIN + base + "/auth/callback"))

    # Prove the same identity can read each private account with a local credential.
    for env in (source, target):
        monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", env)
        monkeypatch.setenv("UAD_CUSTOMER_STORE", str(stores[env].path))
        client = clients[env]
        base = BASES[env]
        assert client.get(base + "/login").status_code == 303
        sdk = providers["client_synthetic_" + env]
        state = sdk.get_authorization_url.call_args.kwargs["state"]
        result = client.get(base + "/auth/callback", params={"code": "code-" + env, "state": state})
        assert result.status_code == 303
        local = client.get(base + "/account/context")
        assert local.status_code == 200
        assert local.json()["accounts"][0]["customer_account_id"] == env + "-account"
        # Exclude the temporary login-state cookie from the cross-environment request.
        token = result.cookies[main.session_cookie_name(BASES[env])]
        cookies[env] = f"{main.session_cookie_name(BASES[env])}={token}"
        client.cookies.clear()

    before = {env: snapshot(store) for env, store in stores.items()}
    # Test both the original cookie and the same credential under the target name.
    for name in (main.session_cookie_name(BASES[source]), main.session_cookie_name(BASES[target])):
        foreign = name + "=" + cookies[source].split("=", 1)[1]
        response = clients[target].get(BASES[target] + "/account/context", headers={"Cookie": foreign})
        assert response.request.headers["cookie"] == foreign
        assert response.status_code in (401, 403)
        assert "Private fixture" not in response.text and "tester" not in response.text
        assert all(env + "-account" not in response.text for env in BASES)
        assert not clients[target].cookies
    assert {env: snapshot(store) for env, store in stores.items()} == before