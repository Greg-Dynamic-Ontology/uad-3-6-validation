"""IT-85R4S3: Show a client only the reports run for it.

Proposed GET /account/reports?client_account_id=... returns {"reports": [...]}
with validation_run_id and roster_membership_id on each entry. Exercise both
company owners, including requests for the other company's report list.
"""
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app import main
from app.services.account_cycle_validation import CycleStore, ROOT


ORIGIN = "https://testserver"
HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
NUMBER = "0008543"
NAME = "Casey Morgan"


def test_it_85_r4_s3_show_a_client_only_its_reports(tmp_path, monkeypatch):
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
        lender, lender_link = add_client("lender", "12025550173")
        assert len({appraiser, lender, other}) == 3
        assert lender_link and lender_link != other_link
        parties = {"colorado": appraiser, "amc": other, "lender": lender}
        with cycles.store.connection() as db:
            for who, account in parties.items():
                user = db.execute("SELECT user_account_id FROM entry_users WHERE workos_user_id=?",
                                  (f"user_{who}",)).fetchone()[0]
                assert db.execute("UPDATE entry_users SET phone_verified=1 WHERE user_account_id=?",
                                  (user,)).rowcount == 1
                db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1) "
                           "ON CONFLICT(customer_account_id, user_account_id, role) DO NOTHING",
                           (account, user))

            # Fund both clients as well as the appraiser so IT-85R5 can change billing.
            for company in (lender, other):
                db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                           (f"lot-{company}", company, f"test-payment-{company}", 2))

        def sign_in(who):
            client.cookies.clear()
            client.cookies.set(main.SESSION_COOKIE_NAME, who)
            authenticated.clear()
            context = client.get("/account/context")
            assert context.status_code == 200 and set(authenticated) == {who}
            assert [a["customer_account_id"] for a in context.json()["accounts"]
                    if a["can_validate"]] == [parties[who]]

        sign_in("colorado")
        report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
        content = report.read_bytes().decode("utf-8-sig")
        links = {"lender": lender_link, "amc": other_link, "private": None}
        runs = {}
        markers = {}
        original = "<AddressLineText>123 Falling Tree Ct</AddressLineText>"
        assert original in content, "SETUP: expected the SF1 subject address"
        for index, (who, link) in enumerate(links.items(), start=1):
            address = f"{8500 + index} Example Lane"
            xml = content.replace(original, f"<AddressLineText>{address}</AddressLineText>", 1)
            package = f"it85r4s3-{who}.xml"
            payload = {"customer_account_id": appraiser, "package_name": package, "xml_text": xml}
            if link is not None:
                payload["roster_membership_id"] = link
            authenticated.clear()
            submitted = client.post(
                "/validation-cycles", params={"customer_account_id": appraiser},
                headers={**HEADERS, "Idempotency-Key": f"it85r4s3-{who}"}, json=payload,
            )
            assert submitted.status_code == 201, f"SETUP: {who} validation HTTP {submitted.status_code}"
            assert authenticated and set(authenticated) == {"colorado"}
            cycle_id = submitted.json()["validation_cycle_id"]
            fresh = CycleStore()
            detail = fresh.detail(cycle_id, appraiser)
            assert detail and detail["cycle"]["actor_id"] == actor
            result = detail["current_result"]
            assert result and result.get("roster_membership_id") == link
            run_id = result["validation_run_id"]
            run, owner = fresh.run(run_id)
            assert owner == appraiser and run["processing_status"] == "completed"
            digest = sha256(xml.encode("utf-8")).hexdigest()
            assert run["source_sha256"] == digest
            runs[who] = run_id
            markers[who] = (run_id, cycle_id, result["validation_result_id"], package, digest, address)
        assert len(set(runs.values())) == 3, "SETUP: three distinct completed reports required"

        def reports_for(company):
            authenticated.clear()
            return client.get("/account/reports", params={"client_account_id": parties[company]})

        for viewer, foreign in (("lender", "amc"), ("amc", "lender")):
            sign_in(viewer)
            own = reports_for(viewer)
            assert own.status_code == 200, (
                f"IT-85R4S3: three validations completed but the authorized {viewer} "
                f"could not retrieve its reports (HTTP {own.status_code})"
            )
            assert authenticated and set(authenticated) == {viewer}
            visible = own.json()["reports"]
            assert isinstance(visible, list)
            assert [(r["validation_run_id"], r["roster_membership_id"]) for r in visible] == [
                (runs[viewer], links[viewer])
            ], f"IT-85R4S3: incorrect report list for {viewer}"
            for hidden in (*markers[foreign], *markers["private"], parties[foreign], links[foreign]):
                assert hidden not in own.text, f"IT-85R4S3: {viewer} received unrelated report data"

            denied = reports_for(foreign)
            assert denied.status_code in (403, 404)
            assert authenticated and set(authenticated) == {viewer}
            for values in markers.values():
                assert all(value not in denied.text for value in values)
