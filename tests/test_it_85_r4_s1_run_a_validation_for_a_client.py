"""IT-85R4S1: Record the selected roster membership on the appraiser's result.

Use the real validation engine, synthetic authenticated identities, and two
active client relationships. IT-85R5 separately specifies credit allocation.
"""
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app import main
from app.services.account_cycle_validation import CycleStore, ROOT


ORIGIN = "https://testserver"
HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
NUMBER = "0008541"
NAME = "Casey Morgan"


def test_it_85_r4_s1_run_a_validation_for_a_client(tmp_path, monkeypatch):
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

    monkeypatch.setattr(main.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        applicant = signup(client, "colorado", "12025550172", "CO")
        appraiser = applicant["customer_account_id"]
        actor = applicant["user_account_id"]
        assert cycles.store.appraiser_verification_for_account(appraiser)["verified"] is True

        def add_client(who, phone):
            company = signup(client, who, phone)["customer_account_id"]
            added = client.post("/account/roster", headers=HEADERS, json={
                "client_account_id": company, "license_number": NUMBER, "issuing_state": "CO",
            })
            assert added.status_code == 201
            membership = added.json()["roster_membership_id"]
            row, = cycles.store.roster_for_client(company)
            assert row["roster_membership_id"] == membership and row["status"] == "active"
            assert row["appraiser_account_id"] == appraiser
            return company, membership

        other, other_link = add_client("amc", "12025550174")
        lender, selected = add_client("lender", "12025550173")
        assert len({appraiser, lender, other}) == 3
        assert selected and selected != other_link
        with cycles.store.connection() as db:
            assert db.execute("UPDATE entry_users SET phone_verified=1 WHERE user_account_id=?",
                              (actor,)).rowcount == 1
            assert db.execute(
                "SELECT 1 FROM entry_memberships WHERE customer_account_id=? AND user_account_id=? "
                "AND role='validator' AND active=1", (appraiser, actor),
            ).fetchone()
            # Supply both possible payers so this scenario stays independent of R5.
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                       ("lender-lot", lender, "synthetic-lender-credit", 2))
        assert cycles.available_credits(appraiser) > 0 and cycles.available_credits(lender) > 0

        client.cookies.clear()
        client.cookies.set(main.SESSION_COOKIE_NAME, "colorado")
        context = client.get("/account/context")
        assert context.status_code == 200 and context.json()["user_account_id"] == actor
        assert [a["customer_account_id"] for a in context.json()["accounts"]
                if a["can_validate"]] == [appraiser]
        report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
        content = report.read_bytes().decode("utf-8-sig")
        authenticated.clear()
        response = client.post(
            "/validation-cycles", params={"customer_account_id": appraiser},
            headers={**HEADERS, "Idempotency-Key": "it85r4s1-selected-client"},
            json={"customer_account_id": appraiser, "roster_membership_id": selected,
                  "package_name": report.name, "xml_text": content},
        )
        assert authenticated and set(authenticated) == {"colorado"}
        assert response.status_code == 201, f"Validation returned HTTP {response.status_code}: {response.text[:200]}"
        assert response.json()["customer_account_id"] == appraiser
        cycle_id = response.json()["validation_cycle_id"]

    fresh = CycleStore()
    assert fresh.store.path == path.resolve()
    detail = fresh.detail(cycle_id, appraiser)
    assert detail and detail["cycle"]["customer_account_id"] == appraiser
    assert detail["cycle"]["actor_id"] == actor
    assert fresh.detail(cycle_id, lender) is None and fresh.detail(cycle_id, other) is None
    result = detail["current_result"]
    assert result and result["validation_cycle_id"] == cycle_id
    run, owner = fresh.run(result["validation_run_id"])
    assert owner == appraiser
    assert run["processing_status"] == "completed"
    assert run["source_sha256"] == sha256(content.encode("utf-8")).hexdigest()
    with fresh.store.connection() as db:
        saved, = db.execute("SELECT document FROM cv_results WHERE cycle_id=?", (cycle_id,)).fetchall()
        assert json.loads(saved["document"]) == result
    assert result.get("roster_membership_id") == selected, (
        "IT-85R4S1: the completed appraiser-owned result must record the selected lender "
        f"membership {selected!r}, found {result.get('roster_membership_id')!r}"
    )
