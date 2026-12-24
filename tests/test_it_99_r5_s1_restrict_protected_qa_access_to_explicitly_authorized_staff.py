"""Proposed QA workspace routes and explicit IT-97 grant for prepared QA fixtures."""
import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.railway_routing import create_router


SCOPE = "prepared-qa-fixtures"


def permissions(store):
    with store.connection() as db:
        return tuple(sorted(tuple(row) for row in db.execute(f"SELECT * FROM {table}"))
                     for table in ("entry_memberships", "persona_assignments", "account_permission_grants"))


@pytest.mark.parametrize("persona,grant,expected", [
    pytest.param("qa_staff", True, 200, id="qa-staff-with-grant"),
    pytest.param("developer", True, 200, id="developer-with-grant"),
    pytest.param("developer", False, 403, id="developer-without-grant"),
    pytest.param("appraiser", False, 403, id="production-only-customer"),
])
def test_restrict_protected_qa_access_to_explicitly_authorized_staff(
    persona, grant, expected, tmp_path, monkeypatch,
):
    production = CustomerValidationStore(tmp_path / "production.sqlite3")
    qa = CustomerValidationStore(tmp_path / "qa.sqlite3")
    for store in (production, qa):
        with store.connection() as db:
            db.execute("INSERT INTO entry_users VALUES ('person', 'identity', 'Tester', '12025550123', 1)")
            if store is production and persona == "appraiser":
                db.execute("INSERT INTO entry_accounts VALUES ('customer', 'Customer', 1)")
                db.execute("INSERT INTO entry_memberships VALUES ('customer', 'person', 'owner', 1)")
                db.execute("INSERT INTO persona_assignments VALUES ('person', 'appraiser', 'customer', 1)")
            if store is qa:
                db.execute("INSERT INTO entry_accounts VALUES (?, 'Synthetic fixtures', 1)", (SCOPE,))
                if persona != "appraiser":
                    db.execute("INSERT INTO persona_assignments VALUES ('person', ?, ?, 1)", (persona, SCOPE))
                if grant:
                    db.execute("INSERT INTO account_permission_grants VALUES "
                               "('person', ?, 'qa:access_workspace', 1)", (SCOPE,))
    before = permissions(production)
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(qa.path))
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": "identity", "email_verified": True})

    async def wrong_deployment(scope, receive, send):
        pytest.fail("QA workspace request reached production")

    gateway = create_router(production=wrong_deployment, qa=main.app,
                            website=PlainTextResponse("Wrong service", status_code=421))
    client = TestClient(gateway, base_url="https://dynamicontology.com", follow_redirects=False)

    def check(status):
        page = client.get("/uad-qa/workspace", headers={"Accept": "text/html"})
        api = client.get("/uad-qa/api/workspace", headers={"Accept": "application/json"})
        assert permissions(production) == before
        assert (page.status_code, api.status_code) == (status, status)
        if status == 200:
            assert page.headers["content-type"].startswith("text/html")
            assert "workspace" in page.text.lower()
            assert api.json()["environment"] == "qa"

    check(expected)
    if grant:
        with qa.connection() as db:
            db.execute("UPDATE account_permission_grants SET active=0 WHERE permission='qa:access_workspace'")
        check(403)