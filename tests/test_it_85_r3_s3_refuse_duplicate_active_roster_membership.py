"""IT-85R3S3: Refuse a duplicate active roster membership.

The first POST creates the link. A repeat returns its original ID.
Compare the complete stored relationship and the authenticated client view.
"""
from contextlib import closing
from io import BytesIO
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app import main
from app.services.account_cycle_validation import CycleStore


ORIGIN = "https://testserver"
HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
NUMBER = "0008533"
NAME = "Casey Morgan"


def account_snapshot(path):
    """Compare committed accounts, access rights, verification and credit records."""
    tables = (
        "entry_users", "entry_accounts", "entry_memberships", "customer_signup_accounts",
        "appraiser_verifications", "customer_signup_grants", "appraiser_license_grants",
        "cv_credit_lots", "cv_credit_history",
    )
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return {table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in tables}


def addition_events(path, client_id):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            """SELECT * FROM entry_audit WHERE customer_account_id=?
               AND event_type='roster_member_added' ORDER BY event_id""",
            (client_id,),
        ).fetchall()


def test_it_85_r3_s3_refuse_duplicate_active_roster_membership(tmp_path, monkeypatch):
    path = tmp_path / "license.sqlite3"
    for key, value in {
        "UAD_CUSTOMER_STORE": str(path),
        "UAD_DEPLOYMENT_ENVIRONMENT": "test",
        "UAD_ACTIVATION_MAX_FAILURES": "3",
        "UAD_ACTIVATION_WINDOW_SECONDS": "60",
        "WORKOS_CLIENT_ID": "client_test_it85",
        "WORKOS_API_KEY": "sk_test_it85",
        "WORKOS_COOKIE_PASSWORD": PASSWORD,
        "WORKOS_REDIRECT_URI": ORIGIN + "/auth/callback",
    }.items():
        monkeypatch.setenv(key, value)
    for name in ("workos_identity_account_links", "user_accounts", "companies",
                 "authorized_company_ids_by_workos_user"):
        monkeypatch.setattr(main.app.state, name, {})

    cycles = CycleStore()
    assert cycles.store.path == path.resolve()
    cycles.initialize()

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    authenticated = []

    def load_session(*, session_data, cookie_password):
        assert cookie_password == PASSWORD
        assert session_data in {"utah", "colorado", "lender"}
        authenticated.append(session_data)
        user = {"id": f"user_{session_data}", "email": f"{session_data}@example.test",
                "email_verified": True}
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(authenticated=True, user=user))

    def lookup(license_number, issuing_state):
        assert license_number == NUMBER and issuing_state in {"UT", "CO"}
        return {"license_number": NUMBER, "issuing_state": issuing_state, "status": "active",
                "name": NAME, "record_reference": f"urn:example:asc:{issuing_state}:{NUMBER}"}

    workos = Mock()
    workos.return_value.user_management.load_sealed_session.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)
    monkeypatch.setattr(main.app.state, "asc_registry", SimpleNamespace(lookup=lookup), raising=False)
    monkeypatch.setattr(main.app.state, "introductory_offer", {
        "version": "it85-roster-test-v1", "grant_credits": 7,
        "eligibility": "verified_appraiser", "expiration": "never",
    }, raising=False)

    def signup(client, who, phone, state=None):
        client.cookies.clear()
        client.cookies.set(main.SESSION_COOKIE_NAME, who)
        person = NAME if state else "Morgan Lee"
        fields = {
            "display_name": person, "phone_number": phone,
            "primary_contact_name": person, "primary_contact_email": f"{who}@example.test",
        }
        if state:
            fields.update(account_type="solo", account_display_name=f"{state} Appraisal",
                          license_number=NUMBER, issuing_state=state)
        else:
            fields.update(account_type="company", account_display_name="Example Lender",
                          company_name="Example Lender")
        response = client.post("/account/setup", headers=HEADERS, json={"user_data": fields})
        assert response.status_code == 201, f"SETUP: {who} signup HTTP {response.status_code}"
        return response.json()

    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        # Insert the wrong state first so a number-only lookup can pick the wrong account.
        other = signup(client, "utah", "12025550171", "UT")["customer_account_id"]
        target = signup(client, "colorado", "12025550172", "CO")["customer_account_id"]
        lender = signup(client, "lender", "12025550173")
        client_id = lender["customer_account_id"]
        assert len({other, target, client_id}) == 3
        for account, state in ((other, "UT"), (target, "CO")):
            proof = cycles.store.appraiser_verification_for_account(account)
            assert proof["verified"] is True
            assert (proof["license_number"], proof["issuing_state"]) == (NUMBER, state)
            assert cycles.available_credits(account) == 7
        owner = cycles.store.user_for_identity("user_lender")
        assert owner["user_account_id"] == lender["user_account_id"]
        memberships = cycles.store.accounts_for_user(owner["user_account_id"])
        assert [(m["customer_account_id"], m["roles"]) for m in memberships] == [(client_id, ["owner"])]
        payload = {"client_account_id": client_id, "license_number": NUMBER, "issuing_state": "CO"}

        def add():
            authenticated.clear()
            response = client.post("/account/roster", headers=HEADERS, json=payload)
            assert authenticated and set(authenticated) == {"lender"}
            return response

        def visible_roster():
            response = client.get("/account/roster", params={"client_account_id": client_id})
            assert response.status_code == 200
            return response.json()["memberships"]

        first = add()
        assert first.status_code == 201, f"SETUP: first addition returned HTTP {first.status_code}"
        membership_id = first.json()["roster_membership_id"]
        assert isinstance(membership_id, str) and membership_id.strip()
        original = CycleStore().store.roster_for_client(client_id)
        assert len(original) == 1
        row = original[0]
        assert row["roster_membership_id"] == membership_id
        assert (row["client_account_id"], row["appraiser_account_id"]) == (client_id, target)
        assert (row["license_number"], row["issuing_state"]) == (NUMBER, "CO")
        assert row["status"] == "active" and row["effective_from"] and row["effective_to"] is None
        visible = visible_roster()
        assert len(visible) == 1 and visible[0]["roster_membership_id"] == membership_id
        events = addition_events(path, client_id)
        assert len(events) == 1
        before = account_snapshot(path)

        duplicate = add()
        assert duplicate.status_code == 200, (
            f"IT-85R3S3: expected the existing membership, received HTTP {duplicate.status_code}"
        )
        assert duplicate.json() == first.json(), "IT-85R3S3: duplicate returned a different membership"
        assert visible_roster() == visible, "IT-85R3S3: the visible roster changed"

    fresh = CycleStore()
    assert fresh.store.path == path.resolve()
    assert fresh.store.roster_for_client(client_id) == original, (
        "IT-85R3S3: duplicate added a row or changed the original membership"
    )
    assert addition_events(path, client_id) == events, "IT-85R3S3: duplicate recorded another addition"
    assert account_snapshot(path) == before, "IT-85R3S3: account or credit records changed"
