"""Cross-deployment operations must be denied and audited before dispatch.

Proposed ServiceCredentials.run_local_operation uses the startup deployment
as the source. The HTTP probe is test-only and adds no application route.
"""
import logging
from unittest.mock import Mock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from app.adapters.customer_rdf_store import CustomerRdfStore
from app.adapters.customer_validation_store import CustomerValidationStore
from app.core.service_credentials import SECRET_SETTINGS, load_service_credentials


@pytest.mark.parametrize("actor", ["service:qa_runtime", "service:scheduled_recovery"])
@pytest.mark.parametrize("operation", ["credentials", "recovery"])
def test_keep_server_secrets_and_job_permissions_local(
    actor, operation, tmp_path, monkeypatch, caplog, capsys,
):
    caplog.set_level(logging.DEBUG)
    store = CustomerValidationStore(tmp_path / "qa.sqlite3")
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(store.path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.setenv("WORKOS_CLIENT_ID", "client_synthetic_qa")
    monkeypatch.setenv("WORKOS_REDIRECT_URI", "https://dynamicontology.com/uad-qa/auth/callback")
    monkeypatch.setenv("UAD_PAYMENT_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("UAD_PAYMENT_MERCHANT_ACCOUNT_ID", "acct_synthetic")
    markers = {name: f"synthetic-private-{name}" for name in SECRET_SETTINGS}
    for name, value in markers.items():
        monkeypatch.setenv(name, value)
    credentials = load_service_credentials(provider_configured=False)
    assert credentials["UAD_DEPLOYMENT_ENVIRONMENT"] == "qa"
    assert all(credentials[name] == value for name, value in markers.items())

    production_secret = "synthetic-production-only-value"
    dispatch = Mock(return_value=production_secret)
    publish = Mock()
    monkeypatch.setattr(CustomerRdfStore, "apply_change", publish)
    run = getattr(credentials, "run_local_operation", None)
    assert callable(run), "Missing deployment-bound service operation guard"

    def attempt():
        return run(actor=actor, operation=operation, target="production",
                   store=store, dispatch=dispatch)

    if actor == "service:qa_runtime":
        probe = FastAPI()

        @probe.get("/probe")
        def browser_request():
            try:
                return attempt()
            except PermissionError as error:
                raise HTTPException(403, str(error)) from None

        with TestClient(probe, follow_redirects=False) as browser:
            response = browser.get("/probe")
        assert response.status_code == 403
        output = response.text + str(response.headers)
    else:
        with pytest.raises(PermissionError) as denied:
            attempt()
        output = str(denied.value)

    dispatch.assert_not_called()
    publish.assert_not_called()
    with store.connection() as db:
        rows = db.execute("""SELECT actor_id, source_environment, target_environment, operation
                             FROM service_access_denials""").fetchall()
        assert [tuple(row) for row in rows] == [(actor, "qa", "production", operation)]
        audit = " ".join(db.iterdump())
    captured = capsys.readouterr()
    evidence = output + audit + caplog.text + captured.out + captured.err
    assert all(value not in evidence for value in (*markers.values(), production_secret))