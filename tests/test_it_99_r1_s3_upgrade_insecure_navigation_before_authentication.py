"""IT-99R1S3. HTTP must upgrade before either UAD service handles the visitor."""
from urllib.parse import urljoin

import pytest
from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient

from app.railway_routing import create_router


@pytest.mark.parametrize("base,service", [("/uad", "production"), ("/uad-qa", "QA")])
@pytest.mark.parametrize("suffix", ["", "/"], ids=["bare", "trailing-slash"])
def test_upgrade_insecure_navigation_before_authentication(base, service, suffix):
    calls = []

    def application(name):
        async def sign_in(scope, receive, send):
            calls.append((name, scope["scheme"]))
            response = PlainTextResponse(f"Protected content for {name}")
            response.set_cookie("session", "synthetic", secure=True, httponly=True)
            await response(scope, receive, send)

        return sign_in

    gateway = create_router(production=application("production"), qa=application("QA"),
                            website=PlainTextResponse("Website", status_code=404))
    insecure = f"http://dynamicontology.com{base}{suffix}"
    secure = f"https://dynamicontology.com{base}"
    with TestClient(gateway, follow_redirects=False) as client:
        response = client.get(insecure)
        assert response.is_redirect, f"HTTP reached {calls} with status {response.status_code}"
        target = urljoin(insecure, response.headers["location"])
        assert target in (secure, secure + "/"), f"First redirect did not upgrade to HTTPS: {target}"
        assert calls == []
        assert "set-cookie" not in response.headers
        assert "Protected content" not in response.text

        # A separate trailing-slash redirect is safe once HTTPS is established.
        landing = client.get(target)
        if landing.is_redirect:
            canonical = urljoin(target, landing.headers["location"])
            assert canonical == secure + "/" and canonical != target
            landing = client.get(canonical)
        assert landing.status_code == 200
        assert calls == [(service, "https")]
        assert landing.text == f"Protected content for {service}"
