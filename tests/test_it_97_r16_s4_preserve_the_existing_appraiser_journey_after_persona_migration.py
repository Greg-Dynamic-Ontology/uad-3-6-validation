"""IT-97R16S4: Exercise the legacy appraiser journey with an isolated identity provider."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
from lxml import etree

from app.services.account_cycle_validation import CycleStore, ROOT


def test_preserve_the_existing_appraiser_journey_after_persona_migration(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_PAYMENT_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("UAD_PAYMENT_MERCHANT_ACCOUNT_ID", "catalog-only")
    monkeypatch.setenv("UAD_PAYMENT_PROVIDER_API_KEY", "dummy-provider-key")
    monkeypatch.setenv("UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET", "dummy-signing-secret")
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE entry_accounts (customer_account_id TEXT PRIMARY KEY, label TEXT, active INTEGER);
            CREATE TABLE entry_users (user_account_id TEXT PRIMARY KEY, workos_user_id TEXT UNIQUE,
                display_name TEXT, internal_phone_number TEXT, phone_verified INTEGER);
            CREATE TABLE entry_memberships (customer_account_id TEXT, user_account_id TEXT,
                role TEXT, active INTEGER, PRIMARY KEY (customer_account_id, user_account_id, role));
            INSERT INTO entry_accounts VALUES ('legacy', 'Legacy appraiser', 1), ('other', 'Private client', 1);
            INSERT INTO entry_users VALUES ('user-a', 'identity-a', 'Appraiser', '12025550123', 1);
            INSERT INTO entry_memberships VALUES ('legacy', 'user-a', 'validator', 1),
                ('legacy', 'user-a', 'reviewer', 1);
        """)

    from app import main
    from app.api import customer_validation_entry as entry

    cycles = CycleStore()
    assert cycles.store.path == path.resolve()
    cycles.initialize()
    assert not cycles.store.list_persona_assignments("user-a")
    with cycles.store.connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES ('lot-a', 'legacy', 'payment-a', 3)")

    # Substitute only the hosted provider. UAD still reads and clears its own cookie.
    credentials = {key: "fixture" for key in ("WORKOS_API_KEY", "WORKOS_CLIENT_ID", "WORKOS_COOKIE_PASSWORD")}
    for module in (main, entry):
        monkeypatch.setattr(module, "credentials_for", lambda request: credentials)
    provider = Mock()
    monkeypatch.setattr(main, "WorkOSClient", lambda **kwargs: provider)
    auth = SimpleNamespace(authenticated=True, session_id="session-a",
                           user={"id": "identity-a", "email_verified": True})
    management = provider.user_management
    management.load_sealed_session.return_value.authenticate.return_value = auth
    management.get_logout_url.return_value = "https://identity.invalid/logout"
    report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    corrected = report.read_text(encoding="utf-8-sig")
    root = etree.fromstring(corrected.encode())
    date, = root.xpath(".//m:AppraisalReportEffectiveDate", namespaces={"m": etree.QName(root).namespace})
    date.text = "invalid-date"
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    with TestClient(main.app, follow_redirects=False) as client:
        monkeypatch.setattr(client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
        client.cookies.set(main.SESSION_COOKIE_NAME, "fixture-session", domain="testserver.local", path="/")
        selected, = client.get("/account/context").json()["accounts"]
        assert selected["customer_account_id"] == "legacy" and selected["can_validate"]
        assert set(selected["roles"]) == {"validator", "reviewer"}
        account = {"customer_account_id": selected["customer_account_id"]}
        payload = {**account, "package_name": report.name, "xml_text": etree.tostring(root, encoding="unicode")}
        started = client.post("/validation-cycles", params=account, json=payload,
                              headers={**headers, "Idempotency-Key": "first-97164"})
        assert started.status_code == 201, started.text[:200]
        url = "/validation-cycles/" + started.json()["validation_cycle_id"]
        first = client.get(url, params=account).json()
        assert first["cycle"]["state"] == "open" and first["current_result"]["findings"]
        assert first["history"] and len(first["attempts"]) == 1
        assert cycles.available_credits("legacy") == 2

        submitted = client.post(url + "/resubmit", params=account, json={**payload, "xml_text": corrected},
                                headers={**headers, "Idempotency-Key": "corrected-97164"})
        assert submitted.status_code in (200, 201), submitted.text[:200]
        latest = client.get(url, params=account).json()
        result_id = latest["current_result"]["validation_result_id"]
        assert result_id != first["current_result"]["validation_result_id"]
        assert len(latest["attempts"]) == 2 and len(latest["history"]) > len(first["history"])
        assert cycles.available_credits("legacy") == 2
        denied = client.get(url, params={"customer_account_id": "other"})
        assert denied.status_code == 403 and result_id not in denied.text

        logout = client.post("/logout", headers=headers)
        assert logout.status_code == 303 and logout.headers["location"] == management.get_logout_url.return_value
        management.get_logout_url.assert_called_once_with(session_id="session-a", return_to="http://testserver/signed-out")
        assert main.SESSION_COOKIE_NAME not in client.cookies
        assert client.get(url, params=account).status_code == 401
        # Simulate hosted logout completion, then retry the original session.
        auth.authenticated = False
        client.cookies.set(main.SESSION_COOKIE_NAME, "fixture-session", domain="testserver.local", path="/")
        replay = client.get(url, params=account)
        assert replay.status_code == 401 and result_id not in replay.text
