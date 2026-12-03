"""IT-75R1S1: open the public signed-out page in a fresh real browser.

Requires the running UAD test server. No WorkOS login, credentials, database
writes, fabricated sessions, or mocked HTTP responses are used.
"""
import os
import re
from urllib.parse import urlsplit

import pytest


@pytest.mark.explicit_playwright
def test_it_75_r1_s1_open_signed_out_return_page_without_authentication():
    from playwright.sync_api import sync_playwright, expect, Error as BrowserError

    base = os.environ.get("UAD_IT75_BASE_URL", "http://localhost:4000").rstrip("/")
    origin = urlsplit(base)
    assert origin.scheme in {"http", "https"} and origin.netloc
    authentication_requests = []
    mutations = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()

        def observe(request):
            parsed = urlsplit(request.url)
            same_origin = (parsed.scheme, parsed.netloc) == (origin.scheme, origin.netloc)
            # Record only method and path, never cookie/header/query contents.
            if same_origin and parsed.path in {"/login", "/auth/callback", "/logout"}:
                authentication_requests.append(parsed.path)
            if not same_origin and request.is_navigation_request():
                authentication_requests.append("external navigation")
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                mutations.append((request.method, parsed.path))

        page.on("request", observe)
        try:
            try:
                response = page.goto(
                    base + "/signed-out", wait_until="domcontentloaded", timeout=30000,
                )
            except BrowserError:
                pytest.fail(
                    "SETUP: browser could not open the running UAD server. "
                    "Keep terminal 2 running and check its address.",
                    pytrace=False,
                )
            assert response is not None
            assert response.status == 200, (
                "IT-75R1S1 requires GET /signed-out to return a public page "
                f"successfully; received HTTP {response.status}."
            )
            assert "text/html" in response.headers.get("content-type", "").lower()
            assert response.request.redirected_from is None, (
                "Opening the public page must not require a redirect through authentication."
            )
            assert urlsplit(page.url).path == "/signed-out"
            expect(page.get_by_role("heading", name="UAD", exact=True)).to_be_visible()
            sign_in = page.get_by_role("link", name="Sign in", exact=True)
            home = page.get_by_role("link", name="Home", exact=True)
            expect(sign_in).to_be_visible()
            expect(home).to_be_visible()
            expect(sign_in).to_have_attribute("href", "/login")
            expect(home).to_have_attribute("href", "/")
            expect(page.locator("#authenticated-user")).to_have_count(0)
            expect(page.locator("#selected-customer-account")).to_have_count(0)
            expect(page.locator("[data-user-account-id]")).to_have_count(0)
            expect(page.locator("[data-customer-account-id]")).to_have_count(0)

            # A direct visit has not performed logout. A neutral "Signed out"
            # page heading is allowed; an assertion of completed revocation is not.
            text = page.locator("body").inner_text()
            assert not re.search(
                r"successfully signed out|you have been signed out|"
                r"your session (?:has been|was) (?:ended|terminated|revoked)",
                text, re.I,
            ), "A direct page visit must not claim it terminated a session."
            assert page.locator('meta[http-equiv="refresh" i]').count() == 0

            # A bounded observation window catches immediate scripted sign-in.
            # It is not a claim about every possible delayed timer.
            page.wait_for_timeout(1000)
            assert page.url == base + "/signed-out"
            assert not authentication_requests, "The page automatically started authentication or logout."
            assert not mutations, "Opening the return page must not make a mutating request."

            # Confirm the public Home action is usable without signing in.
            home.click()
            page.wait_for_url(base + "/", wait_until="domcontentloaded", timeout=30000)
            assert not authentication_requests
        finally:
            context.close()
            browser.close()
