"""IT-97R4S4: Use only the selected sponsor's credits."""

import pytest
from app.services import account_cycle_validation as service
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
NUMBER = "0008551"
NAME = "Casey Morgan"


@pytest.mark.parametrize("sponsor", ["amc", "lender"])
def test_use_only_the_selected_sponsors_credits(tmp_path, monkeypatch, sponsor):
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

        amc, amc_link = add_client("amc", "12025550174")
        lender, lender_link = add_client("lender", "12025550173")
        accounts = {"appraiser": appraiser, "lender": lender, "amc": amc}
        assert len(set(accounts.values())) == 3
        assert amc_link != lender_link
        selected = {"amc": amc_link, "lender": lender_link}[sponsor]
        funded = "amc" if sponsor == "lender" else "lender"
        with cycles.store.connection() as db:
            assert db.execute("UPDATE entry_users SET phone_verified=1 WHERE user_account_id=?",
                              (actor,)).rowcount == 1
            assert db.execute(
                "SELECT 1 FROM entry_memberships WHERE customer_account_id=? AND user_account_id=? "
                "AND role='validator' AND active=1", (appraiser, actor),
            ).fetchone()
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                       ("other-lot", accounts[funded], "synthetic-other-credit", 3))

        def ledger():
            reader = CycleStore()
            assert reader.store.path == path.resolve()
            balances = {name: reader.available_credits(key) for name, key in accounts.items()}
            with reader.store.connection() as db:
                lots = {row["lot_id"]: (row["account_id"], row["remaining"])
                        for row in db.execute("SELECT * FROM cv_credit_lots")}
                events = [json.loads(row["document"]) for row in db.execute(
                    "SELECT document FROM cv_credit_history ORDER BY event_id")]
            return balances, lots, events

        before, original_lots, history = ledger()
        assert before == {"appraiser": 7, sponsor: 0, funded: 3}
        client.cookies.clear()
        client.cookies.set(main.SESSION_COOKIE_NAME, "colorado")
        context = client.get("/account/context")
        assert context.status_code == 200 and context.json()["user_account_id"] == actor
        assert [a["customer_account_id"] for a in context.json()["accounts"]
                if a["can_validate"]] == [appraiser]
        report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
        content = report.read_bytes().decode("utf-8-sig")
        payload = {"customer_account_id": appraiser, "package_name": report.name, "xml_text": content}
        payload["roster_membership_id"] = selected
        validate = Mock(wraps=service.validation_service.validate)
        monkeypatch.setattr(service.validation_service, "validate", validate)

        def submit(key):
            authenticated.clear()
            response = client.post(
                "/validation-cycles", params={"customer_account_id": appraiser},
                headers={**HEADERS, "Idempotency-Key": key}, json=payload,
            )
            assert authenticated and set(authenticated) == {"colorado"}
            return response

        denied = submit("it97r4s4-unfunded")
        assert denied.status_code == 402
        validate.assert_not_called()
        assert ledger() == (before, original_lots, history)
