"""Focused IS-2 origin-boundary checks; no provider or live sign-in."""

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.api.payment_request_security import require_same_origin_payment_request


def _request(headers, *, session=True):
    values = [("host", "testserver"), *headers]
    if session:
        # Merely selects cookie-request handling; no identity is authenticated.
        values.append(("cookie", "wos_session=synthetic-unit-input"))
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/credit-quotes",
        "root_path": "",
        "query_string": b"",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "headers": [(key.encode("ascii"), value.encode("ascii")) for key, value in values],
    })


@pytest.mark.parametrize("headers", [
    [],
    [("origin", "null")],
    [("origin", "https://untrusted.example")],
    [("origin", "https://untrusted.example"), ("referer", "http://testserver/pay")],
    [("origin", "http://testserver.untrusted.example")],
    [("origin", "http://testserver:81")],
    [("origin", "https://testserver")],
    [("origin", "http://testserver/path")],
    [("origin", "http://user@testserver")],
    [("origin", "http://testserver:invalid")],
    [("origin", "http://testserver"), ("sec-fetch-site", "cross-site")],
    [("origin", "http://testserver"), ("sec-fetch-site", "same-site")],
    [("origin", "http://testserver"), ("origin", "https://untrusted.example")],
    [("sec-fetch-site", "same-origin")],
    [("referer", "https://untrusted.example/pay")],
])
def test_reject_untrusted_or_missing_cookie_request_source(headers):
    with pytest.raises(HTTPException) as caught:
        require_same_origin_payment_request(_request(headers))
    assert caught.value.status_code == 403


@pytest.mark.parametrize("headers", [
    [("origin", "http://testserver")],
    [("origin", "http://testserver:80"), ("sec-fetch-site", "same-origin")],
    [("referer", "http://testserver/credit-packages?view=current")],
])
def test_allow_verified_same_origin_cookie_request(headers):
    require_same_origin_payment_request(_request(headers))


def test_reject_explicit_untrusted_origin_without_cookie():
    with pytest.raises(HTTPException) as caught:
        require_same_origin_payment_request(_request(
            [("origin", "https://untrusted.example")], session=False,
        ))
    assert caught.value.status_code == 403


def test_cookie_free_headerless_transport_does_not_require_browser_evidence():
    # Authentication and authorization still run in each payment route first.
    # This transport check alone cannot grant an identity or billing authority.
    require_same_origin_payment_request(_request([], session=False))
