"""IT-99R3S3. One browser, two mounted deployments, synthetic hosted logout."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.railway_routing import create_router


ORIGIN = "https://dynamicontology.com"
CLIENTS = {"/uad": "client_synthetic_production", "/uad-qa": "client_synthetic_staging"}


@pytest.mark.parametrize("base", list(CLIENTS), ids=["production", "qa"])
def test_end_only_the_intended_session(base, tmp_path, monkeypatch):
    peer = next(root for root in CLIENTS if root != base)
    identity = dict(id="user_synthetic", email_verified=True, email="tester@example.test")
    management = {root: Mock() for root in CLIENTS}
    hosted_sessions = set()
    tokens = {}

    def provider(*, api_key, client_id):
        root = next(key for key, value in CLIENTS.items() if value == client_id)
        return SimpleNamespace(user_management=management[root])

    def deployment(root):
        sdk = management[root]
        sdk.get_authorization_url.return_value = "https://auth.example.test/login"
        sdk.authenticate_with_code.return_value = SimpleNamespace(
            user=SimpleNamespace(to_dict=lambda: identity), impersonator=None,
            access_token="access-" + root, refresh_token="refresh-" + root)
        sdk.get_logout_url.return_value = "https://auth.example.test/logout" + root

        def load(*, session_data, cookie_password):
            # A copied sealed session can still validate locally until token expiry.
            auth = SimpleNamespace(authenticated=session_data == tokens.get(root),
                                   session_id="sid-" + root, user=identity)
            return SimpleNamespace(authenticate=lambda: auth)

        sdk.load_sealed_session.side_effect = load

        async def service(scope, receive, send):
            scope["state"]["service_credentials"] = dict(
                WORKOS_CLIENT_ID=CLIENTS[root], WORKOS_API_KEY="sk_test_it99",
                WORKOS_COOKIE_PASSWORD=("A" if root == "/uad" else "B") * 43 + "=",
                WORKOS_REDIRECT_URI=ORIGIN + root + "/auth/callback")
            await main.app(scope, receive, send)

        return service

    monkeypatch.setattr(main, "WorkOSClient", provider)
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "fixture.sqlite3"))
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO entry_users VALUES ('tester', ?, 'Tester', '12025550123', 1)",
                   (identity["id"],))
        db.execute("INSERT INTO entry_accounts VALUES ('fixture', 'Test account', 1)")
        db.execute("INSERT INTO entry_memberships VALUES ('fixture', 'tester', 'owner', 1)")

    gateway = create_router(production=deployment("/uad"), qa=deployment("/uad-qa"),
                            website=PlainTextResponse("Wrong destination", status_code=404))
    browser = TestClient(gateway, base_url=ORIGIN, follow_redirects=False)
    for root in (peer, base):
        assert browser.get(root + "/login").status_code == 303
        state = management[root].get_authorization_url.call_args.kwargs["state"]
        signed_in = browser.get(root + "/auth/callback", params={"state": state, "code": "code-" + root})
        assert signed_in.status_code == 303
        tokens[root] = signed_in.cookies[main.session_cookie_name(root)].strip(chr(34))
        hosted_sessions.add("sid-" + root)
        assert browser.get(root + "/account/context").status_code == 200

    assert browser.get(peer + "/account/context").status_code == 200, "Second sign-in replaced the first session"
    logout = browser.post(base + "/logout", headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"})
    assert logout.status_code == 303
    sdk = management[base]
    assert logout.headers["location"] == sdk.get_logout_url.return_value
    sdk.get_logout_url.assert_called_once_with(session_id="sid-" + base, return_to=ORIGIN + base + "/signed-out")
    management[peer].get_logout_url.assert_not_called()

    # Simulate following the provider redirect and returning to the approved page.
    params = sdk.get_logout_url.call_args.kwargs
    hosted_sessions.remove(params["session_id"])
    assert hosted_sessions == {"sid-" + peer}
    landing = browser.get(params["return_to"])
    assert landing.status_code == 200 and "You have been signed out." in landing.text
    assert browser.get(base + "/account/context").status_code == 401
    assert browser.get(peer + "/account/context").status_code == 200
    assert management[peer].load_sealed_session.call_args.kwargs["session_data"] == tokens[peer]

    replay = TestClient(gateway, base_url=ORIGIN, follow_redirects=False)
    copied = {"Cookie": f"{main.session_cookie_name(base)}={tokens[base]}"}
    assert replay.get(base + "/account/context", headers=copied).status_code == 401