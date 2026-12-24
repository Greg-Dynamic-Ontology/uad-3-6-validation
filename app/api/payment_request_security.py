"""IS-2R2S1: enforce browser origin before payment mutations.

Authentication and billing authorization run first. Cookie-authenticated
requests must establish a same-origin source. Headerless, cookie-free
requests remain subject to the caller's authentication boundary; this
module never grants authentication or trusts a claimed API identity.
"""

from urllib.parse import urlsplit

from fastapi import HTTPException, Request


def _origin(value: str, *, referer: bool = False):
    if not value or value != value.strip():
        return None
    if any(character.isspace() for character in value) or "\\" in value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        if not referer and (parsed.path or parsed.query or parsed.fragment):
            return None
        port = parsed.port
        return (
            parsed.scheme,
            parsed.hostname.lower(),
            port if port is not None else (443 if parsed.scheme == "https" else 80),
        )
    except ValueError:
        return None


def require_same_origin_payment_request(request: Request) -> None:
    """Reject forged or ambiguous browser evidence before any side effect."""
    from app import main

    def reject():
        raise HTTPException(403, "Payment operations require a same-origin request.")

    for name in ("origin", "referer", "sec-fetch-site"):
        if len(request.headers.getlist(name)) > 1:
            reject()

    site = request.headers.get("sec-fetch-site")
    if site is not None and site.lower() not in {"same-origin", "none"}:
        reject()

    # A mounted application path is not part of the browser origin.
    expected = _origin(str(request.base_url.replace(path="")))
    if expected is None:
        reject()

    supplied = request.headers.get("origin")
    referer = request.headers.get("referer")
    if supplied is not None:
        # An explicit invalid Origin can never be repaired by Referer.
        if _origin(supplied) != expected:
            reject()
        return

    if referer is not None:
        if _origin(referer, referer=True) != expected:
            reject()
        return

    # Fetch metadata alone is not a substitute for source verification.
    # Real UAD browser authentication uses this session cookie. Existing
    # isolated tests substitute identity without creating a browser session.
    if main.session_cookie_name(request.scope.get("root_path", "")) in request.cookies or site is not None:
        reject()
