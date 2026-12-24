"""Exercise real QA HTML in local Chromium. The quote confirmation route is proposed."""
import re

import pytest
from playwright.sync_api import sync_playwright
from starlette.responses import PlainTextResponse

from app.api import customer_validation_entry as entry
from app.railway_routing import create_router
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_99_r1_s1_route_by_complete_path_segment import local_https, tls


@pytest.mark.parametrize("width,height", [(1280, 800), (390, 844)], ids=["desktop", "mobile"])
@pytest.mark.parametrize("screen", [
    "sign-in", "dashboard", "validation-results", "checkout-confirmation", "checkout-return", "error",
])
def test_keep_a_visible_and_accessible_qa_label(
    screen, width, height, tls, billing_client, monkeypatch,
):
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    cycles = CycleStore()
    cycles.initialize()
    account = "customer_account_id=" + ACCOUNT_ID
    path, status = "/", 200

    def identity(request):
        if screen == "error":
            raise RuntimeError("Synthetic error for the shared UAD error page")
        if screen != "sign-in":
            return {"id": IDENTITY_ID, "email_verified": True}

    monkeypatch.setattr(entry, "_verified_identity", identity)
    if screen == "validation-results":
        with cycles.store.connection() as db:
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'reviewer', 1)", (ACCOUNT_ID, USER_ID))
        saved = dict(cycle={"state": "passed-and-closed"}, submissions=[], current_result=dict(
            validation_run={}, constraint_sets=[], findings=[], schema={"version": "3.6"},
            validation_result_id="fixture-result", validation_submission_id="submission",
            validation_attempt_id="attempt", validation_run_id="run"))
        monkeypatch.setattr(CycleStore, "detail", lambda *args, **kwargs: saved)
        path = "/validation/?" + account + "&validation_cycle_id=fixture"
    elif screen == "checkout-confirmation":
        quote = billing_client.post("/credit-quotes", json={
            "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500"})
        assert quote.status_code == 201
        path = "/credit-quotes/" + quote.json()["quote_id"] + "/confirm?" + account
    elif screen == "checkout-return":
        path = "/credit-packages?" + account + "&checkout=success"
    elif screen == "error":
        path, status = "/credit-packages?" + account, 500

    async def qa(scope, receive, send):
        scope.setdefault("state", {}).update(billing_client.app_state)
        scope["state"]["shared_deployment"] = True
        await billing_client.app(scope, receive, send)

    other = PlainTextResponse("Wrong deployment", status_code=421)
    gateway = create_router(production=other, qa=qa, website=other)
    url = "https://dynamicontology.com/uad-qa" + path
    failures = []
    with local_https(gateway, tls) as (address, _), sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-proxy-server",
            f"--host-resolver-rules=MAP dynamicontology.com 127.0.0.1:{address[1]}, MAP * ~NOTFOUND"])
        try:
            page = browser.new_page(viewport={"width": width, "height": height},
                                    is_mobile=width < 500, ignore_https_errors=True)
            page.set_default_timeout(5000)
            for step in ("open", "refresh"):
                response = page.goto(url) if step == "open" else page.reload()
                assert response.status == status, f"{screen} {step}: HTTP {response.status}"
                assert "text/html" in response.headers["content-type"]
                if screen == "dashboard":
                    page.locator("#authenticated-user").wait_for()
                elif screen == "sign-in":
                    page.get_by_role("link", name="Sign in", exact=True).first.wait_for()
                elif screen == "validation-results":
                    assert "fixture-result" in page.locator("body").inner_text()
                if not re.search(r"\bQA\b", page.title(), re.I):
                    failures.append(step + ": missing QA title")
                banner = page.get_by_role("banner").filter(has_text=re.compile(r"\bQA\b", re.I))
                if banner.count() != 1 or not banner.is_visible():
                    failures.append(step + ": missing accessible QA banner")
                    continue
                text = " ".join(banner.inner_text().lower().split())
                assert "synthetic" in text and "data" in text
                assert "simulated" in text and "payment" in text
                for position in ("0", "document.body.scrollHeight"):
                    page.evaluate(f"window.scrollTo(0, {position})")
                    assert banner.evaluate("""el => {
                        const r = el.getBoundingClientRect();
                        return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth;
                    }"""), "QA banner escaped the viewport"
        finally:
            browser.close()
    assert not failures, failures