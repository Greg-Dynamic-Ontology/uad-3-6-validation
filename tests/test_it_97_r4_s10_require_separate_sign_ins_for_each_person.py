"""IT-97R4S10: Require separate sign-ins for each person."""

from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


def test_require_separate_sign_ins_for_each_person(billing_client, monkeypatch, tmp_path):
    from app import main
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    with store.connection() as db:
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])
        db.execute("INSERT INTO entry_users VALUES ('second', 'identity-two', 'Second', '12025550124', 1)")

    # Substitute only the hosted identity check. Each browser has its own cookie jar.
    sessions = {"owner-session": IDENTITY_ID, "second-session": "identity-two"}

    def verified_identity(request):
        identity = sessions.get(request.cookies.get(main.SESSION_COOKIE_NAME))
        if identity:
            return {"id": identity, "email_verified": True}
        return None

    monkeypatch.setattr(entry, "_verified_identity", verified_identity)
    billing_client.cookies.set(main.SESSION_COOKIE_NAME, "owner-session")
    account = {"customer_account_id": ACCOUNT_ID}
    owner = billing_client.get("/account/context").json()
    assert owner["user_account_id"] == USER_ID
    assert billing_client.get("/validation-cycles", params=account).status_code == 200

    # Naming the owner and account cannot substitute for signing in or grant access.
    claim = {**account, "user_account_id": USER_ID, "workos_user_id": IDENTITY_ID}

    def no_delegation(response):
        assert "set-cookie" not in response.headers
        assert "owner-session" not in response.text
        assert USER_ID not in response.text and IDENTITY_ID not in response.text

    with TestClient(main.app, follow_redirects=False) as second:
        anonymous = second.get("/validation-cycles", params=claim)
        assert anonymous.status_code == 401, anonymous.text
        no_delegation(anonymous)
        assert not second.cookies

        second.cookies.set(main.SESSION_COOKIE_NAME, "second-session")
        context = second.get("/account/context", params=claim)
        assert context.status_code == 200
        no_delegation(context)
        assert context.json()["user_account_id"] == "second"
        assert context.json()["accounts"] == []
        denied = second.get("/validation-cycles", params=claim)
        assert denied.status_code == 403, denied.text
        no_delegation(denied)
        assert store.accounts_for_user("second") == []

        # A separate account grant illustrates access without sharing the owner's login.
        with store.connection() as db:
            db.execute("INSERT INTO entry_accounts VALUES ('independent', 'Independent', 1)")
            db.execute("INSERT INTO entry_memberships VALUES ('independent', 'second', 'validator', 1)")
        own = second.get("/validation-cycles", params={"customer_account_id": "independent"})
        assert own.status_code == 200, own.text
        assert second.get("/validation-cycles", params=claim).status_code == 403
        assert second.cookies.get(main.SESSION_COOKIE_NAME) == "second-session"

    assert billing_client.get("/account/context").json() == owner
