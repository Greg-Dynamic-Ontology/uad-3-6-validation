"""Shared-origin session isolation in Chromium with local HTTPS and synthetic WorkOS."""
from base64 import urlsafe_b64encode
import json
from types import SimpleNamespace
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright
from starlette.responses import PlainTextResponse
from workos.session import unseal_data

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.railway_routing import create_router
from tests.test_it_99_r1_s1_route_by_complete_path_segment import local_https, tls


ORIGIN = "https://dynamicontology.com"
BASES = ("/uad", "/uad-qa")


def test_protect_sessions_on_the_shared_browser_origin(tmp_path, monkeypatch, tls):
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "synthetic.sqlite3"))
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO entry_users VALUES ('private-user', 'synthetic-id', 'Private Tester', '12025550123', 1)")
        db.execute("INSERT INTO entry_accounts VALUES ('private-account', 'Private fixture', 1)")
        db.execute("INSERT INTO entry_memberships VALUES ('private-account', 'private-user', 'owner', 1)")

    keys = {base: urlsafe_b64encode(bytes([i]) * 32).decode() for i, base in enumerate(BASES, 1)}
    validated = set()
    local_requests = []

    def provider(*, client_id, api_key):
        base = client_id.removeprefix("synthetic")

        def authorize(*, provider, redirect_uri, state):
            return redirect_uri + "?" + urlencode({"code": "synthetic", "state": state})

        def exchange(*, code):
            user = dict(id="synthetic-id", email_verified=True, email="tester@example.test")
            return SimpleNamespace(user=SimpleNamespace(to_dict=lambda: user), impersonator=None,
                                   access_token="synthetic-access:" + base, refresh_token="synthetic-refresh:" + base)

        def load(*, session_data, cookie_password):
            data = unseal_data(session_data, cookie_password)
            if cookie_password == keys[base] and data["access_token"] == "synthetic-access:" + base:
                validated.add(base)
            auth = SimpleNamespace(authenticated=True, user=data["user"], session_id=data["access_token"])
            return SimpleNamespace(authenticate=lambda: auth)

        return SimpleNamespace(user_management=SimpleNamespace(
            get_authorization_url=authorize, authenticate_with_code=exchange, load_sealed_session=load))

    monkeypatch.setattr(main, "WorkOSClient", provider)

    def deployment(base):
        async def serve(scope, receive, send):
            local_requests.append(scope["path"])
            scope.setdefault("state", {})["service_credentials"] = dict(
                WORKOS_CLIENT_ID="synthetic" + base, WORKOS_API_KEY="sk_test_synthetic",
                WORKOS_COOKIE_PASSWORD=keys[base], WORKOS_REDIRECT_URI=ORIGIN + base + "/auth/callback")
            await main.app(scope, receive, send)
        return serve

    gateway = create_router(production=deployment("/uad"), qa=deployment("/uad-qa"),
                            website=PlainTextResponse("Wrong site", status_code=404))
    failures = []
    with local_https(gateway, tls) as (address, _), sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-proxy-server",
            f"--host-resolver-rules=MAP dynamicontology.com 127.0.0.1:{address[1]}, MAP * ~NOTFOUND"])
        try:
            page = browser.new_page(ignore_https_errors=True)
            page.set_default_timeout(8000)
            sessions = {}
            for base in BASES:
                home = page.goto(ORIGIN + base + "/login", wait_until="networkidle")
                assert home.status == 200 and page.url == ORIGIN + base + "/"
                callback = home.request.redirected_from.response()
                assert callback.url.startswith(ORIGIN + base + "/auth/callback?")
                issued = [v.split("=", 1)[0] for v in callback.header_values("set-cookie")
                          if "max-age=0" not in v.lower()]
                cookie, = [c for c in page.context.cookies() if c["name"] in issued and c["path"] == base]
                sessions[base] = cookie
                assert cookie["secure"] and cookie["httpOnly"]
                assert cookie["name"] + "=" not in page.evaluate("document.cookie")
                storage = page.evaluate("""async () => ({
                    local: {...localStorage}, session: {...sessionStorage},
                    databases: await indexedDB.databases(), caches: await caches.keys()
                })""")
                assert not storage["databases"] and not storage["caches"]
                markers = ["private-user", "private-account", "Private Tester", "Private fixture",
                           "synthetic-access:", "synthetic-refresh:", "sk_test_synthetic",
                           *keys.values(), *(c["value"] for c in sessions.values())]
                assert not any(marker in json.dumps(storage) for marker in markers)

            if len({c["name"] for c in sessions.values()}) != 2:
                failures.append("Production and QA use the same session cookie name")
            def context(root):
                path = root + "/account/context"
                count = local_requests.count(path)
                result = page.evaluate("""async path => {
                    const r = await fetch(path, {redirect: "manual"});
                    return {status: r.status, cache: r.headers.get("cache-control") || "",
                            data: r.ok ? await r.json() : null};
                }""", path)
                assert local_requests.count(path) == count + 1
                return result

            for base in BASES:
                response = context(base)
                assert response["status"] == 200 and response["data"]["user_account_id"] == "private-user"
                if "no-store" not in {v.strip() for v in response["cache"].lower().split(",")}:
                    failures.append(base + " account context lacks no-store")
            assert validated == set(BASES)

            for source, target in (BASES, BASES[::-1]):
                # Even under the receiving cookie name a foreign credential must fail.
                page.context.add_cookies([{**sessions[target], "value": sessions[source]["value"]}])
                denied = context(target)
                assert denied["status"] in (401, 403)
                page.context.add_cookies([sessions[target]])
        finally:
            browser.close()
    assert not failures, failures