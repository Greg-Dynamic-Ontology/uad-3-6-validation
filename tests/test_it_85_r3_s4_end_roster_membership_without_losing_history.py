"""IT-85R3S4: End a roster membership without losing history.

Proposed contract: POST /account/roster/{membership_id}/end with client_account_id.
An ended roster_membership_id must be rejected at POST /validation-cycles.
A synthetic prior result supplies the historical link. IT-85R4 covers its creation.
"""
import json
from app.api import account_validation_cycles as cycle_api
from contextlib import closing
from datetime import datetime, timezone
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
NUMBER = "0008534"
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


def test_it_85_r3_s4_end_roster_membership_without_losing_history(tmp_path, monkeypatch):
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
        created = client.post("/account/roster", headers=HEADERS, json={
            "client_account_id": client_id, "license_number": NUMBER, "issuing_state": "CO",
        })
        assert created.status_code == 201
        membership_id = created.json()["roster_membership_id"]
        original, = cycles.store.roster_for_client(client_id)
        assert original["roster_membership_id"] == membership_id
        assert original["appraiser_account_id"] == target
        assert original["status"] == "active" and original["effective_to"] is None

        def sign_in(who):
            client.cookies.clear()
            client.cookies.set(main.SESSION_COOKIE_NAME, who)
            authenticated.clear()

        def visible():
            response = client.get("/account/roster", params={"client_account_id": client_id})
            assert response.status_code == 200
            return response.json()["memberships"]

        assert [m["roster_membership_id"] for m in visible()] == [membership_id]
        with cycles.store.connection() as db:
            # Ensure unrelated phone verification cannot cause the expected denial.
            assert db.execute(
                "UPDATE entry_users SET phone_verified=1 WHERE workos_user_id=?",
                ("user_colorado",),
            ).rowcount == 1
            assert db.execute(
                """SELECT 1 FROM entry_memberships JOIN entry_users USING(user_account_id)
                   WHERE customer_account_id=? AND workos_user_id=? AND role='validator' AND active=1""",
                (target, "user_colorado"),
            ).fetchone()
            db.execute("INSERT INTO account_validation_cycles VALUES (?, ?, ?)",
                       ("prior-cycle", target, "closed"))
            db.execute("INSERT INTO cv_cycles VALUES (?, ?)", ("prior-cycle", json.dumps({
                "validation_cycle_id": "prior-cycle", "customer_account_id": target,
                "roster_membership_id": membership_id,
            })))
            db.execute("INSERT INTO cv_results VALUES (?, ?, ?, ?)",
                       ("prior-result", "prior-cycle", "prior-run", json.dumps({
                           "validation_result_id": "prior-result", "run_id": "prior-run",
                           "roster_membership_id": membership_id,
                       })))

        def history():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                return {table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                        for table in ("account_validation_cycles", "cv_cycles", "cv_results",
                                      "cv_attempts", "cv_submissions", "cv_requests",
                                      "cv_validation_entitlements")}

        sign_in("colorado")
        context = client.get("/account/context")
        assert context.status_code == 200
        assert any(a["customer_account_id"] == target and a["can_validate"]
                   for a in context.json()["accounts"]), "SETUP: appraiser must be authorized"
        before = account_snapshot(path)
        prior = history()
        sign_in("lender")
        start = datetime.now(timezone.utc)
        ended = client.post(f"/account/roster/{membership_id}/end", headers=HEADERS,
                            json={"client_account_id": client_id})
        finish = datetime.now(timezone.utc)
        assert ended.status_code in (200, 204), (
            f"IT-85R3S4: authorized owner could not end the active membership "
            f"(HTTP {ended.status_code})"
        )
        assert authenticated and set(authenticated) == {"lender"}
        assert visible() == []
        retained, = CycleStore().store.roster_for_client(client_id)
        assert retained["status"] == "ended" and retained["effective_to"]
        end = datetime.fromisoformat(retained["effective_to"])
        assert end.utcoffset() is not None and start.replace(microsecond=0) <= end <= finish
        assert end >= datetime.fromisoformat(original["effective_from"])
        assert retained == {**original, "status": "ended", "effective_to": retained["effective_to"]}
        assert history() == prior
        assert json.loads(prior["cv_results"][0][3])["roster_membership_id"] == retained["roster_membership_id"]

        sign_in("colorado")
        # Observe and stop accidental execution before it can consume credits.
        submit = Mock(side_effect=AssertionError("Ended membership reached validation"))
        monkeypatch.setattr(cycle_api, "submit_new_cycle", submit)
        blocked = client.post("/validation-cycles", params={"customer_account_id": target},
                              headers={**HEADERS, "Idempotency-Key": "it85-after-end"},
                              json={"customer_account_id": target, "roster_membership_id": membership_id,
                                    "package_name": "new.xml", "xml_text": "<REPORT/>"})
        assert authenticated and set(authenticated) == {"colorado"}
        submit.assert_not_called()
        assert blocked.status_code in (403, 409)
        assert "membership" in blocked.json()["detail"].casefold()
        assert history() == prior
        assert account_snapshot(path) == before
        assert CycleStore().store.roster_for_client(client_id) == [retained]
