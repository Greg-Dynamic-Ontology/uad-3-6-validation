"""IS-8R2S4: Diagnostic displays must name settings and mask every secret."""

from io import StringIO
import logging
from pprint import pformat
import re
import secrets
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from app.core import service_credentials


SECRET_NAMES = (
    "WORKOS_API_KEY",
    "WORKOS_COOKIE_PASSWORD",
    "UAD_PAYMENT_PROVIDER_API_KEY",
    "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET",
)
IDENTIFIERS = {
    "WORKOS_CLIENT_ID": "client_dummy_is8",
    "WORKOS_REDIRECT_URI": "http://localhost:4000/auth/callback",
    "UAD_PAYMENT_ENVIRONMENT": "sandbox",
    "UAD_PAYMENT_MERCHANT_ACCOUNT_ID": "merchant_dummy_is8",
}

# ADR-0024 illustrates an asterisk mask. Accept other explicit redaction
# markers too, without requiring a particular ordering, spacing or layout.
MASK = r"(?:\*{3,}|[•●]{3,}|[xX]{4,}|[\[<]?(?:redacted|masked|hidden|sensitive)[\]>]?)"


def display(settings, channel):
    if channel == "repr":
        return repr(settings)
    if channel == "pretty-print":
        return pformat(settings, width=72)

    stream = StringIO()
    if channel == "print":
        print(settings, file=stream)
    else:
        # Exercise real logging interpolation without publishing to root
        # handlers, pytest capture, or a persistent application log.
        logger = logging.Logger("is8.settings.probe", level=logging.INFO)
        logger.propagate = False
        handler = logging.StreamHandler(stream)
        logger.addHandler(handler)
        try:
            logger.info("Settings %s" if channel == "log-str" else "Settings %r", settings)
        finally:
            logger.removeHandler(handler)
            handler.close()
    return stream.getvalue()


@pytest.mark.parametrize("channel", ["print", "repr", "pretty-print", "log-str", "log-repr"])
def test_is_8_r2_s4_keep_secret_values_hidden_when_settings_are_displayed(
    monkeypatch, channel
):
    # Give the real loader a private environment. Its normal secret removal
    # must never consume credentials belonging to the developer or pytest.
    values = {name: secrets.token_urlsafe(32) for name in SECRET_NAMES}
    values["WORKOS_COOKIE_PASSWORD"] = Fernet.generate_key().decode("ascii")
    supplied = {**IDENTIFIERS, **values}
    monkeypatch.setattr(
        service_credentials, "os", SimpleNamespace(environ=supplied.copy())
    )
    settings = service_credentials.load_service_credentials(provider_configured=True)

    for name, value in supplied.items():
        if settings.get(name) != value:
            pytest.fail(f"SETUP: the loader did not retain {name}", pytrace=False)

    rendered = display(settings, channel)
    problems = []
    for name, value in values.items():
        if value in rendered:
            problems.append(f"{name} exposed its value")
    for name in supplied:
        if not re.search(rf"\b{re.escape(name)}\b", rendered):
            problems.append(f"{name} missing")
        elif name in values:
            # Each name must be paired with its own mask. A shared marker
            # elsewhere in the diagnostic does not establish redaction.
            pattern = (
                rf"""\b{re.escape(name)}\b['"]?\s*[:=]\s*['"]?"""
                rf"""(?i:{MASK})['"]?(?=$|[\s,;)\]}}])"""
            )
            if not re.search(pattern, rendered):
                problems.append(f"{name} lacks an explicit mask")

    for name, value in supplied.items():
        if settings.get(name) != value:
            problems.append(f"display changed the stored value of {name}")

    # Never put the rendered credential object or secret values into a failure.
    if problems:
        pytest.fail(f"IS-8R2S4 ({channel}): " + ", ".join(problems), pytrace=False)
