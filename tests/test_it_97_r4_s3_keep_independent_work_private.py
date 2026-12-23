"""IT-97R4S3: A private validation stays with the appraiser.

No roster selection is sent. Two clients have active relationships with
the appraiser and independent validation permissions on their own accounts.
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
NUMBER = "0008542"
NAME = "Casey Morgan"


def test_keep_independent_work_private(tmp_path, monkeypatch):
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

            # Both sponsors can pay, but neither was selected for this order.
            for sponsor in (other, lender):
                db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 3)",
                           (f"lot-{sponsor}", sponsor, f"payment-{sponsor}"))

        def ledger():
            with cycles.store.connection() as db:
                balances = dict(db.execute(
                    "SELECT account_id, SUM(remaining) FROM cv_credit_lots GROUP BY account_id"
                ))
                events = [json.loads(row[0]) for row in db.execute(
                    "SELECT document FROM cv_credit_history ORDER BY event_id"
                )]
                return balances, events

        def sign_in(who):
            client.cookies.clear()
            client.cookies.set(main.SESSION_COOKIE_NAME, who)
            authenticated.clear()
            context = client.get("/account/context")
            assert context.status_code == 200 and set(authenticated) == {who}
            assert [a["customer_account_id"] for a in context.json()["accounts"]
                    if a["can_validate"]] == [parties[who]]

        sign_in("colorado")
        before, history = ledger()
        assert before[appraiser] >= 1 and before[other] == before[lender] == 3
        report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
        content = report.read_bytes().decode("utf-8-sig")
        authenticated.clear()
        response = client.post(
            "/validation-cycles", params={"customer_account_id": appraiser},
            headers={**HEADERS, "Idempotency-Key": "it97r4s3-private"},
            json={"customer_account_id": appraiser,
                  "package_name": report.name, "xml_text": content},
        )
        assert authenticated and set(authenticated) == {"colorado"}
        assert response.status_code == 201, f"Validation returned HTTP {response.status_code}: {response.text[:200]}"
        assert response.json()["customer_account_id"] == appraiser
        cycle_id = response.json()["validation_cycle_id"]

        after, events = ledger()
        assert after == {**before, appraiser: before[appraiser] - 1}
        assert events[:len(history)] == history
        debit, = [e for e in events[len(history):] if e["event_type"] == "validation_credit_consumed"]
        assert debit["customer_account_id"] == appraiser and debit["actor_id"] == actor
        assert debit["quantity"] == 1 and debit.get("roster_membership_id") is None

        own = {"customer_account_id": appraiser}
        cycle_url = f"/validation-cycles/{cycle_id}"
        detail_response = client.get(cycle_url, params=own)
        assert detail_response.status_code == 200
        result = detail_response.json()["current_result"]
        run_id = result["validation_run_id"]
        run_url = f"/validation-runs/{run_id}"
        assert client.get(run_url).status_code == 200
        assert client.get("/validation/", params={**own, "validation_cycle_id": cycle_id}).status_code == 200
        assert result.get("roster_membership_id") is None, (
            "IT-97R4S3: UAD assigned a client without an explicit selection"
        )
        for who in ("amc", "lender"):
            sign_in(who)
            scope = {"customer_account_id": parties[who]}
            reports = client.get("/account/reports", params={"client_account_id": parties[who]})
            assert reports.status_code == 200
            assert reports.json()["reports"] == []
            listed = client.get("/validation-cycles", params=scope)
            assert listed.status_code == 200
            assert listed.json()["cycles"] == [], f"IT-97R4S3: private cycle listed for {who}"
            for denied in (
                client.get(cycle_url, params=scope),
                client.get(cycle_url, params=own),
                client.get(run_url),
                client.get("/validation/", params={**scope, "validation_cycle_id": cycle_id}),
                client.get("/validation/", params={**own, "validation_cycle_id": cycle_id}),
            ):
                assert denied.status_code in (403, 404), (
                    f"IT-97R4S3: {who} private report request returned HTTP {denied.status_code}"
                )
                for value in (report.name, run_id, cycle_id, result["validation_result_id"],
                              sha256(content.encode("utf-8")).hexdigest()):
                    assert value not in denied.text
            assert set(authenticated) == {who}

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
    assert detail["cycle"].get("roster_membership_id") is None
    assert result.get("roster_membership_id") is None
    assert run.get("roster_membership_id") is None
    for link in (other_link, lender_link):
        assert link not in saved["document"], "IT-97R4S3: private result contains a client link"
