"""IT-99R1S2. Drive real browser navigation against isolated ASGI services."""
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import sync_playwright
from starlette.responses import PlainTextResponse
from tests.test_it_99_r1_s1_route_by_complete_path_segment import local_https, tls

from app.railway_routing import create_router
from app.services.account_cycle_validation import CycleStore, ROOT
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


ORIGIN = "https://dynamicontology.com"


@pytest.mark.parametrize("base", ["/uad", "/uad-qa"], ids=["production", "qa"])
def test_keep_application_navigation_under_the_correct_base(base, tls, billing_client, tmp_path, monkeypatch):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    cycles = CycleStore()
    assert cycles.store.path.parent == tmp_path.resolve()
    cycles.initialize()
    with cycles.store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, 'solo', '{}', CURRENT_TIMESTAMP)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])
        db.execute("INSERT INTO appraiser_verifications VALUES (?, '0009711', 'CO', CURRENT_DATE, 'asc-9711')",
                   (ACCOUNT_ID,))

    other = PlainTextResponse("Wrong deployment", status_code=421)
    gateway = create_router(
        production=billing_client.app if base == "/uad" else other,
        qa=billing_client.app if base == "/uad-qa" else other,
        website=PlainTextResponse("Website", status_code=404),
    )
    requests = []
    violations = []

    def inside(url):
        target = urlsplit(url)
        parts = target.path.split("/")
        return (target.scheme == "https" and target.netloc == "dynamicontology.com"
                and parts[1:2] == [base[1:]] and not {"uad", "uad-qa"}.intersection(parts[2:]))

    def observe(request):
        item = (request.method, urlsplit(request.url).path)
        requests.append(item)
        if not inside(request.url):
            violations.append(item)

    # Browser interception can miss redirect hops. Resolve the public host only
    # to the ephemeral local TLS listener and block all other hostnames.
    with local_https(gateway, tls) as (address, _), sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=[
            "--no-proxy-server",
            f"--host-resolver-rules=MAP dynamicontology.com 127.0.0.1:{address[1]}, MAP * ~NOTFOUND",
        ])
        try:
            page = browser.new_page(service_workers="block", ignore_https_errors=True)
            page.set_default_timeout(5000)
            page.on("request", observe)
            home = page.goto(ORIGIN + base, wait_until="networkidle")
            assert home.status == 200
            assert not violations, f"Requests escaped {base}: {violations}"
            assert ("GET", base + "/assets/css/site.css") in requests
            assert ("GET", base + "/account/context") in requests
            link = page.locator("#customer-validation-accounts a")
            assert inside(link.evaluate("a => a.href"))
            link.click()
            page.wait_for_load_state("networkidle")
            assert not violations
            deep = page.url
            assert urlsplit(deep).path == base + "/validation/"
            assert parse_qs(urlsplit(deep).query)["customer_account_id"] == [ACCOUNT_ID]
            assert page.reload(wait_until="networkidle").status == 200
            assert page.url == deep and not violations
            button = page.get_by_role("button", name="Sign out", exact=True)
            assert button.evaluate("b => b.form.action") == ORIGIN + base + "/logout"
            with page.expect_response(lambda r: r.request.method == "POST") as submitted:
                button.click()
            assert submitted.value.status in (200, 302, 303)
            page.wait_for_load_state("networkidle")
            assert ("POST", base + "/logout") in requests
            assert inside(page.url) and not violations
        finally:
            browser.close()
