"""Production UI isolation on local HTTPS with a temporary billing account."""
import re
from urllib.parse import unquote

import pytest
from playwright.sync_api import sync_playwright
from starlette.responses import PlainTextResponse

from app.api import customer_validation_entry as entry
from app.railway_routing import create_router
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, billing_client,
)
from tests.test_it_99_r1_s1_route_by_complete_path_segment import local_https, tls


@pytest.mark.parametrize("screen", ["dashboard", "purchase-confirmation"])
def test_keep_qa_messaging_out_of_production(screen, tls, billing_client, monkeypatch):
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {
        "id": IDENTITY_ID, "email_verified": True,
    })
    CycleStore().initialize()
    path = "/"
    if screen == "purchase-confirmation":
        response = billing_client.post("/credit-quotes", json={
            "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500",
        })
        assert response.status_code == 201
        path = f"/credit-quotes/{response.json()['quote_id']}/confirm?customer_account_id={ACCOUNT_ID}"

    async def production(scope, receive, send):
        scope.setdefault("state", {}).update(billing_client.app_state)
        scope["state"]["shared_deployment"] = True
        await billing_client.app(scope, receive, send)

    other = PlainTextResponse("Wrong deployment", status_code=421)
    gateway = create_router(production=production, qa=other, website=other)
    with local_https(gateway, tls) as (address, _), sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-proxy-server",
            f"--host-resolver-rules=MAP dynamicontology.com 127.0.0.1:{address[1]}, MAP * ~NOTFOUND"])
        try:
            page = browser.new_page(ignore_https_errors=True)
            page.set_default_timeout(5000)
            url = "https://dynamicontology.com/uad" + path
            assert page.goto(url).status == 200
            if screen == "dashboard":
                page.locator("#authenticated-user").wait_for()
            else:
                page.get_by_role("heading", name="Checkout confirmation").wait_for()
                assert "500 credits" in page.locator("main").inner_text()
            assert page.url == url
            text = page.title() + " " + page.locator("body").inner_text()
            assert not re.search(r"\b(?:QA|sandbox|synthetic|simulated)\b", text, re.I)
            for role in ("banner", "button", "link"):
                assert not page.get_by_role(role, name=re.compile(r"\b(?:QA|sandbox)\b", re.I)).count()
            targets = page.locator("a[href], form[action], [formaction]").evaluate_all(
                "els => els.map(el => el.formAction || el.href || el.action)"
            )
            for target in targets:
                assert not re.search(r"/uad-qa(?:[/?#]|$)|\bsandbox\b|cs_test_", unquote(target), re.I)
        finally:
            browser.close()
