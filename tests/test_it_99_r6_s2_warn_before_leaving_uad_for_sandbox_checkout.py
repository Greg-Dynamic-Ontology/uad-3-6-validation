"""IT-99R6S2: checkout-specific warnings beyond the site-wide QA banner."""
import re

import pytest
from playwright.sync_api import sync_playwright
from starlette.responses import PlainTextResponse

from app.api import customer_validation_entry as entry
from app.railway_routing import create_router
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, billing_client,
)
from tests.test_it_99_r1_s1_route_by_complete_path_segment import local_https, tls


@pytest.fixture
def qa_page(tls, billing_client, monkeypatch):
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {
        "id": IDENTITY_ID, "email_verified": True,
    })

    async def qa(scope, receive, send):
        scope.setdefault("state", {}).update(billing_client.app_state)
        scope["state"]["shared_deployment"] = True
        await billing_client.app(scope, receive, send)

    other = PlainTextResponse("Wrong deployment", status_code=421)
    gateway = create_router(production=other, qa=qa, website=other)
    with local_https(gateway, tls) as (address, _), sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-proxy-server",
            f"--host-resolver-rules=MAP dynamicontology.com 127.0.0.1:{address[1]}, MAP * ~NOTFOUND"])
        try:
            page = browser.new_page(ignore_https_errors=True)
            page.set_default_timeout(5000)
            yield page
        finally:
            browser.close()


BASE = "https://dynamicontology.com/uad-qa"
ACCOUNT = "customer_account_id=" + ACCOUNT_ID


def test_final_action_visibly_identifies_sandbox_checkout(qa_page, billing_client):
    quote = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500",
    })
    assert quote.status_code == 201
    url = f"{BASE}/credit-quotes/{quote.json()['quote_id']}/confirm?{ACCOUNT}"
    assert qa_page.goto(url).status == 200
    assert qa_page.url == url
    main = qa_page.get_by_role("main")
    label = re.compile(r"(?=.*\bsandbox\b)(?=.*\bcheckout\b)", re.I | re.S)
    action = main.get_by_role("button", name=label).or_(main.get_by_role("link", name=label))
    assert action.count() == 1, "The final action must explicitly identify sandbox checkout"
    assert action.is_visible() and action.is_enabled()
    assert label.search(action.inner_text()), "The warning must also be visible before leaving UAD"


def test_checkout_return_identifies_the_transaction_as_simulated(qa_page):
    url = f"{BASE}/credit-packages?{ACCOUNT}&checkout=success"
    assert qa_page.goto(url).status == 200
    # The general QA banner alone does not describe this particular transaction.
    main = qa_page.get_by_role("main")
    text = " ".join(main.inner_text().split())
    subject = r"\b(?:transaction|payment|purchase|checkout)\b"
    simulated = r"\bsimulated\b"
    assert re.search(
        rf"{subject}[^.!?]{{0,60}}{simulated}|{simulated}[^.!?]{{0,60}}{subject}", text, re.I
    ), "The checkout return must identify the transaction as simulated"
