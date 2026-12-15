"""IT-85R3S2: One appraiser on several client rosters.

Proposed GET /account/roster?client_account_id=... returns {"memberships": [...]}
for an authorized owner. Another company's roster must be inaccessible.
"""
from contextlib import closing
import pytest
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
NUMBER = "0008532"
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


@pytest.mark.parametrize("viewer,other", [("lender", "amc"), ("amc", "lender")])
def test_it_85_r3_s2_one_appraiser_on_several_client_rosters(tmp_path, monkeypatch, viewer, other):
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
        assert session_data in {"amc", "colorado", "lender"}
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
        person = NAME if state else {"lender": "Morgan Lee", "amc": "Alex Lane"}[who]
        fields = {
            "display_name": person, "phone_number": phone,
            "primary_contact_name": person, "primary_contact_email": f"{who}@example.test",
        }
        if state:
            fields.update(account_type="solo", account_display_name=f"{state} Appraisal",
                          license_number=NUMBER, issuing_state=state)
        else:
            label = {"lender": "Example Lender", "amc": "Example AMC"}[who]
            fields.update(account_type="company", account_display_name=label, company_name=label)
        response = client.post("/account/setup", headers=HEADERS, json={"user_data": fields})
        assert response.status_code == 201, f"SETUP: {who} signup HTTP {response.status_code}"
        return response.json()

    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        target = signup(client, "colorado", "12025550172", "CO")["customer_account_id"]
        companies = {
            "lender": signup(client, "lender", "12025550173"),
            "amc": signup(client, "amc", "12025550174"),
        }
        ids = {who: company["customer_account_id"] for who, company in companies.items()}
        assert len({target, *ids.values()}) == 3
        assert cycles.store.appraiser_verification_for_account(target)["verified"] is True
        before = account_snapshot(path)

        def as_owner(who):
            client.cookies.clear()
            client.cookies.set(main.SESSION_COOKIE_NAME, who)
            authenticated.clear()

        def add(who):
            as_owner(who)
            result = client.post("/account/roster", headers=HEADERS, json={
                "client_account_id": ids[who], "license_number": NUMBER, "issuing_state": "CO",
            })
            assert result.status_code == 201, f"IT-85R3S2: {who} addition HTTP {result.status_code}"
            assert authenticated and set(authenticated) == {who}
            membership_id = result.json()["roster_membership_id"]
            assert isinstance(membership_id, str) and membership_id.strip()
            return membership_id

        lender_id = add("lender")
        original = CycleStore().store.roster_for_client(ids["lender"])
        assert len(original) == 1 and original[0]["status"] == "active"
        assert original[0]["appraiser_account_id"] == target
        assert not CycleStore().store.roster_for_client(ids["amc"])
        membership = {"lender": lender_id, "amc": add("amc")}
        assert membership["lender"] != membership["amc"]
        fresh = CycleStore().store
        assert fresh.roster_for_client(ids["lender"]) == original
        for who, account_id in ids.items():
            rows = fresh.roster_for_client(account_id)
            assert len(rows) == 1
            row = rows[0]
            assert row["roster_membership_id"] == membership[who]
            assert row["client_account_id"] == account_id
            assert row["appraiser_account_id"] == target
            assert row["status"] == "active" and row["effective_to"] is None
            assert (row["license_number"], row["issuing_state"]) == (NUMBER, "CO")
        assert account_snapshot(path) == before

        # Exercise both reads with the same browser identity. Only the requested ID changes.
        as_owner(viewer)
        def read(who):
            return client.get("/account/roster", params={"client_account_id": ids[who]})

        own = read(viewer)
        assert own.status_code == 200, (
            f"IT-85R3S2: both memberships persisted, but the {viewer} owner "
            f"could not read its own roster (HTTP {own.status_code})"
        )
        assert authenticated and set(authenticated) == {viewer}
        visible = own.json()["memberships"]
        assert isinstance(visible, list) and len(visible) == 1
        assert visible[0]["roster_membership_id"] == membership[viewer]
        assert visible[0]["client_account_id"] == ids[viewer]
        assert visible[0]["appraiser_account_id"] == target
        assert visible[0]["status"] == "active"
        authenticated.clear()
        denied = read(other)
        assert denied.status_code in (403, 404)
        assert authenticated and set(authenticated) == {viewer}
        for response in (own, denied):
            for hidden in (ids[other], membership[other], companies[other]["user_account_id"],
                           f"{other}@example.test", f"Example {other}"):
                assert hidden.casefold() not in response.text.casefold()
        assert target not in denied.text
        assert NUMBER not in denied.text
        assert account_snapshot(path) == before
