"""IS-5R2S1: Generate an unpredictable activation code.

The issuer is an authorized administrator by scenario precondition. Exercise
the real customer invitation service without sending email. Grant size and
expiry are test-only. Check the current secrets.token_hex implementation
by observing its actual output, without substituting predictable randomness.
"""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import logging

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations


def _require_private(code, text, channel):
    # Avoid assertion introspection that could repeat a credential on failure.
    normalized = text.casefold()
    if code.casefold() in normalized or code.replace("-", "").casefold() in normalized:
        pytest.fail(f"IS-5R2S1: activation code disclosed in {channel}", pytrace=False)


def test_is_5_r2_s1_generate_an_unpredictable_activation_code(
    tmp_path, monkeypatch, caplog, capsys
):
    path = tmp_path / "is5-r2s1.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    terms = invitations.CustomerInvitationTerms(grant_credits=9, lifetime=timedelta(days=11))
    issued_at = datetime(2027, 2, 8, 16, 45, tzinfo=timezone.utc)
    caplog.set_level(logging.DEBUG)
    real_token_hex = invitations.secrets.token_hex
    draws = []

    def observe_entropy(*args, **kwargs):
        value = real_token_hex(*args, **kwargs)
        draws.append(value)
        return value

    issued = []
    # Hold recipient, issuer and timestamp fixed so they cannot explain variation.
    with monkeypatch.context() as patch:
        patch.setattr(invitations.secrets, "token_hex", observe_entropy)
        for _ in range(2):
            draws.clear()
            item = invitations.issue_customer_invitation(
                store, recipient_email="recipient@example.test",
                issued_by="is5-r2s1-administrator", terms=terms, now=issued_at,
            )
            code = item.activation_code
            if not code or code not in item.message:
                pytest.fail("IS-5R2S1: missing credential in the intended invitation")
            if not draws or code.replace("-", "").casefold() not in draws:
                pytest.fail("IS-5R2S1: code did not use the fresh secure random output")
            issued.append(item)

    if issued[0].activation_code == issued[1].activation_code:
        pytest.fail("IS-5R2S1: identical recipient and issuer produced a repeated code")

    with store.connection() as db:
        rows = dict(db.execute(
            "SELECT invitation_id, activation_code_digest FROM customer_invitations"
        ))
        # Includes all persistent audit tables in this isolated customer store.
        persisted = "\n".join(db.iterdump())
    assert len(rows) == 2
    for item in issued:
        code = item.activation_code
        if rows.get(item.invitation_id) != sha256(code.encode()).hexdigest():
            pytest.fail("IS-5R2S1: stored verifier differs from the expected digest")
        _require_private(code, persisted, "persistent verification or audit records")
        saved = invitations.find_customer_invitation(store, item.invitation_id)
        assert saved is not None
        if saved.activation_code is not None or saved.message:
            pytest.fail("IS-5R2S1: stored invitation returned credential-bearing fields")

    captured = capsys.readouterr()
    for item in issued:
        _require_private(item.activation_code, caplog.text, "service logs")
        _require_private(item.activation_code, captured.out + captured.err, "console output")

        # Model ordinary logging by a caller. Format in memory only, without
        # emitting credentials to pytest, log handlers or a file.
        for style in ("%s", "%r"):
            record = logging.LogRecord(
                "uad.invitation", logging.INFO, __file__, 0,
                "Issued invitation " + style, (item,), None,
            )
            rendered = logging.Formatter().format(record)
            _require_private(item.activation_code, rendered, f"ordinary {style} invitation logging")
