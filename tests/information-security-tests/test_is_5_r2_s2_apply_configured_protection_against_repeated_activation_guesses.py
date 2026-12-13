"""IS-5R2S2: Apply configured protection against repeated activation guesses.

Proposed test contract, not production policy:
* UAD_ACTIVATION_MAX_FAILURES per verified identity in a fixed window of
  UAD_ACTIVATION_WINDOW_SECONDS starting with the first failure.
* Further attempts are blocked until the window ends, including a valid code.
* The service denial has internal retry_after_seconds while restricted.
  Its public text must not distinguish invitation presence or code validity.
* The existing service boundary exposes denial text, not an HTTP response.
"""

from datetime import datetime, timedelta, timezone
import logging
import secrets

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations


def _business_state(store):
    tables = ("customer_invitations", "entry_users", "entry_accounts",
              "entry_memberships", "cv_credit_lots", "cv_credit_history")
    with store.connection() as db:
        existing = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        return {
            name: [tuple(row) for row in db.execute(f"SELECT * FROM {name}")]
            if name in existing else [] for name in tables
        }


@pytest.mark.parametrize("limit,window", [(2, 60), (4, 120)], ids=["two-in-60s", "four-in-120s"])
def test_is_5_r2_s2_apply_configured_protection_against_repeated_activation_guesses(
    tmp_path, monkeypatch, caplog, capsys, limit, window
):
    path = tmp_path / "is5-r2s2.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_ACTIVATION_MAX_FAILURES", str(limit))
    monkeypatch.setenv("UAD_ACTIVATION_WINDOW_SECONDS", str(window))
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    caplog.set_level(logging.DEBUG)
    start = datetime(2027, 2, 8, 16, 45, tzinfo=timezone.utc)
    recipient = invitations.SignedInIdentity("test-recipient", "invited@example.test", True)
    other = invitations.SignedInIdentity("test-other", "other@example.test", True)
    invitation = invitations.issue_customer_invitation(
        store, recipient_email=recipient.email, issued_by="is5-r2s2-administrator",
        terms=invitations.CustomerInvitationTerms(grant_credits=9, lifetime=timedelta(days=11)),
        now=start - timedelta(minutes=1),
    )
    valid = invitation.activation_code
    assert valid and invitation.status == "pending"
    assert invitation.expires_at > start + timedelta(seconds=window)
    before = _business_state(store)
    attempted = set()

    def guess():
        while True:
            value = "-".join(secrets.token_hex(2).upper() for _ in range(3))
            if value != valid and value not in attempted:
                return value

    def denied(identity, code, second, restricted):
        attempted.add(code)
        data = invitations.InvitationOnboardingData(
            display_name="Test Appraiser", phone_number="12025550173", account_type="solo",
            account_information={
                "display_name": "Test Appraisal",
                "primary_contact_name": "Test Appraiser",
                "primary_contact_email": identity.email,
            },
        )
        try:
            invitations.activate_customer_invitation(
                store, activation_code=code, identity=identity, onboarding_data=data,
                now=start + timedelta(seconds=second),
            )
        except invitations.CustomerInvitationActivationDenied as error:
            message = str(error)
            retry = getattr(error, "retry_after_seconds", None)
            diagnostic = repr(error)
        else:
            pytest.fail("IS-5R2S2: activation succeeded during a denied attempt")

        assert _business_state(store) == before, "Denial changed invitation, accounts or credits"
        captured = capsys.readouterr()
        with store.connection() as db:
            persisted = "\n".join(db.iterdump())
        text = "\n".join((message, diagnostic, caplog.text, captured.out, captured.err, persisted))
        folded = text.casefold().replace("-", "")
        for secret in attempted | {valid}:
            if secret.casefold().replace("-", "") in folded:
                pytest.fail("IS-5R2S2: credential disclosed in response, diagnostics or store",
                            pytrace=False)
        if not message.strip() or any(u.email in message.casefold() for u in (recipient, other)):
            pytest.fail("IS-5R2S2: unsafe or empty public denial", pytrace=False)
        if restricted:
            if retry != window - second:
                pytest.fail(
                    f"IS-5R2S2: after {limit} failed guesses, expected restriction for "
                    f"{window - second} more seconds under the configured policy",
                    pytrace=False,
                )
        else:
            assert retry in (None, 0), "Restricted before threshold or after window expiry"
        return message

    for second in range(limit):
        invited_response = denied(recipient, guess(), second, False)
        assert denied(other, guess(), second, False) == invited_response

    blocked = denied(recipient, guess(), limit, True)
    assert denied(other, guess(), limit, True) == blocked
    # A known-good code for the verified intended recipient cannot bypass the lock.
    assert denied(recipient, valid, window - 1, True) == blocked
    assert denied(other, guess(), window - 1, True) == blocked
    # Check expiry without relying on the separate successful onboarding scenario.
    assert denied(recipient, guess(), window, False) == invited_response
    assert denied(other, guess(), window, False) == invited_response
