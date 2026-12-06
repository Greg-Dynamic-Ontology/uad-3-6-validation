"""IT-77R2S2: Enforce the schema gate through customer submission paths.

Uses:
* The production application and customer-account routes.
* A real Chromium browser for the browser example.
* A temporary SQLite customer store with synthetic test credits.
* Real account authorization, schema validation, and persistence.
* Observers around the real validation service and data evaluator.

Only the external verified-identity boundary is substituted.
This tests submission integration, not hosted sign-in or application startup.
"""

from hashlib import sha256
from pathlib import Path
import secrets
import socket
import threading
import time
from unittest.mock import Mock
from urllib.parse import urlencode, urlsplit
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
import uvicorn
from playwright.sync_api import expect

# Import main first because the account routers reference each other.
from app import main as main_module
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import account_validation_cycles as cycle_routes
from app.api import customer_validation_entry as entry_routes
from app.services import account_cycle_validation as cycle_service
from app.services import validation as validation_module


ROOT = Path(__file__).resolve().parents[1]
SOURCE_XML = (
    ROOT
    / "tests"
    / "fixtures"
    / "it_46"
    / "r1"
    / "s1"
    / "SF1_Appraisal_v1.4.xml"
)


@pytest.fixture
def schema_gate_customer_app(tmp_path, monkeypatch):
    """Run an isolated application with a permitted customer and one credit."""
    store_path = tmp_path / "customer-validation.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(store_path))
    monkeypatch.setattr(
        main_module.app.state,
        "configuration_file",
        ROOT / "config" / "configuration.ttl",
    )

    user_id = "it77-user-" + uuid4().hex
    account_id = "it77-account-" + uuid4().hex
    identity_id = "it77-identity-" + uuid4().hex
    session_token = secrets.token_urlsafe(32)

    store = CustomerValidationStore()
    assert store.path == store_path.resolve()

    with store.connection() as db:
        db.execute(
            "INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
            (user_id, identity_id, "IT-77 test user", "13035550123", 1),
        )
        db.execute(
            "INSERT INTO entry_accounts VALUES (?, ?, ?)",
            (account_id, "IT-77 test account", 1),
        )
        db.execute(
            "INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
            (account_id, user_id, "validator", 1),
        )

    cycle_store = cycle_service.CycleStore(store)
    cycle_store.initialize()
    with store.connection() as db:
        db.execute(
            "INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
            (
                "it77-lot-" + uuid4().hex,
                account_id,
                "it77-synthetic-payment-" + uuid4().hex,
                1,
            ),
        )

    def verified_test_identity(request):
        supplied = request.cookies.get(main_module.SESSION_COOKIE_NAME, "")
        if secrets.compare_digest(supplied, session_token):
            return {"id": identity_id}
        return None

    # Substitute only the external identity boundary. Real membership,
    # account activity, operating-mode, and credit checks still execute.
    monkeypatch.setattr(
        entry_routes,
        "_verified_identity",
        verified_test_identity,
    )

    # Give this test its own production service instance and run registry.
    service = validation_module.ValidationService()
    monkeypatch.setattr(cycle_service, "validation_service", service)
    monkeypatch.setattr(cycle_routes, "validation_service", service)

    evaluator_spy = Mock(
        wraps=validation_module.evaluate_required_data,
    )
    monkeypatch.setattr(
        validation_module,
        "evaluate_required_data",
        evaluator_spy,
    )
    schema_spy = Mock(
        wraps=validation_module.validate_uad36_xml_bytes,
    )
    monkeypatch.setattr(
        validation_module,
        "validate_uad36_xml_bytes",
        schema_spy,
    )
    validation_spy = Mock(wraps=service.validate)
    monkeypatch.setattr(service, "validate", validation_spy)

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]

    server = uvicorn.Server(
        uvicorn.Config(
            main_module.app,
            host="127.0.0.1",
            port=port,
            lifespan="off",
            ws="none",
            access_log=False,
            log_level="error",
        )
    )
    thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [listener]},
        daemon=True,
    )
    thread.start()

    try:
        deadline = time.monotonic() + 15
        while not server.started and thread.is_alive():
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        assert server.started, "SETUP: isolated test application did not start."

        yield {
            "base": f"http://127.0.0.1:{port}",
            "account_id": account_id,
            "user_id": user_id,
            "session_token": session_token,
            "service": service,
            "cycle_store": cycle_store,
            "schema_spy": schema_spy,
            "evaluator_spy": evaluator_spy,
            "validation_spy": validation_spy,
        }
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        listener.close()
        assert not thread.is_alive(), (
            "TEARDOWN: isolated test application did not stop."
        )


@pytest.mark.parametrize(
    "submission_path",
    ["customer-account-browser", "report-validation-api"],
)
def test_it_77_r2_s2_enforce_schema_gate_through_customer_paths(
    submission_path,
    schema_gate_customer_app,
    browser,
):
    state = schema_gate_customer_app
    base = state["base"]
    account_id = state["account_id"]
    query = urlencode({"customer_account_id": account_id})
    submission_url = base + "/validation-cycles?" + query

    assert SOURCE_XML.is_file(), (
        f"SETUP: required appraisal fixture is missing: {SOURCE_XML}"
    )
    source_bytes = SOURCE_XML.read_bytes()
    root = ET.fromstring(source_bytes)
    valuation_analysis = next(
        root.iter(
            f"{{{validation_module.NAMESPACE}}}VALUATION_ANALYSIS"
        ),
        None,
    )
    assert valuation_analysis is not None, (
        "SETUP: the report must contain the expected UAD context."
    )
    ET.SubElement(
        valuation_analysis,
        (
            f"{{{validation_module.NAMESPACE}}}"
            "IT77R2S2_UNDECLARED_SCHEMA_ELEMENT"
        ),
    ).text = "Deliberate schema violation"

    xml_text = ET.tostring(root, encoding="unicode")
    content = xml_text.encode("utf-8")
    digest = sha256(content).hexdigest()
    package_name = f"IT-77R2S2-{submission_path}.xml"

    # Independently establish the Given with the real schema validator.
    reference = validation_module.validate_uad36_xml_bytes(
        package_name=package_name,
        xml_bytes=content,
    )
    assert reference.well_formed is True
    assert reference.schema_valid is False, (
        "SETUP: the prepared report must violate the governed schema."
    )
    assert reference.findings
    expected_findings = [
        finding.model_dump(mode="json")
        for finding in reference.findings
    ]
    state["schema_spy"].reset_mock()

    context = browser.new_context()
    context.set_default_timeout(30000)
    context.add_cookies(
        [
            {
                "name": main_module.SESSION_COOKIE_NAME,
                "value": state["session_token"],
                "url": base,
            }
        ]
    )

    try:
        # Confirm real authorization and submission prerequisites.
        identity_response = context.request.get(base + "/account/context")
        assert identity_response.status == 200, (
            "SETUP: the test identity must resolve to a customer account."
        )
        identity = identity_response.json()
        assert identity["user_account_id"] == state["user_id"]
        assert identity["operating_mode"] != "demo"
        assert any(
            item["customer_account_id"] == account_id
            and item["can_validate"]
            for item in identity["accounts"]
        ), "SETUP: active account validation permission is required."
        assert state["cycle_store"].available_credits(account_id) == 1

        if submission_path == "customer-account-browser":
            page = context.new_page()
            navigation = page.goto(
                base + "/validation/?" + query,
                wait_until="domcontentloaded",
            )
            assert navigation is not None and navigation.status == 200
            expect(
                page.locator("#selected-customer-account")
            ).to_have_attribute("data-customer-account-id", account_id)

            page.get_by_role(
                "button", name="New validation cycle", exact=True
            ).click()
            page.get_by_label(
                "Appraisal XML report", exact=True
            ).set_input_files(
                {
                    "name": package_name,
                    "mimeType": "application/xml",
                    "buffer": content,
                }
            )
            submit = page.get_by_role(
                "button", name="Validate Appraisal", exact=True
            )
            expect(submit).to_be_enabled()

            captured = []

            def is_submission_url(url):
                parsed = urlsplit(url)
                return (
                    parsed.netloc == urlsplit(base).netloc
                    and parsed.path == "/validation-cycles"
                )

            def forward_submission(route):
                if route.request.method != "POST":
                    route.continue_()
                    return
                # Forward the genuine browser request once. Preserve the
                # real response; do not replace application behavior.
                upstream = route.fetch(timeout=180000, max_redirects=0)
                captured.append((upstream.status, upstream.json()))
                route.fulfill(response=upstream)

            page.route(is_submission_url, forward_submission)
            try:
                with page.expect_response(
                    lambda response: (
                        is_submission_url(response.url)
                        and response.request.method == "POST"
                    ),
                    timeout=180000,
                ):
                    submit.click()
            finally:
                page.unroute(is_submission_url, forward_submission)

            assert len(captured) == 1, (
                "IT-77R2S2: one browser submission must reach the API."
            )
            status, response_body = captured[0]
        else:
            response = context.request.post(
                submission_url,
                data={
                    "customer_account_id": account_id,
                    "package_name": package_name,
                    "xml_text": xml_text,
                },
                headers={"Idempotency-Key": "it77-" + uuid4().hex},
                timeout=180000,
            )
            status = response.status
            response_body = response.json()

        # Prove that this submission actually reached production validation.
        assert state["validation_spy"].call_count == 1, (
            f"IT-77R2S2 [{submission_path}]: the authorized submission "
            "must reach the validation service exactly once; "
            f"got HTTP {status} and "
            f"{state['validation_spy'].call_count} service calls."
        )
        state["schema_spy"].assert_called_once_with(
            package_name=package_name,
            xml_bytes=content,
        )
        assert state["evaluator_spy"].call_count == 0, (
            f"IT-77R2S2 [{submission_path}]: schema-invalid content must "
            "not reach any data evaluation."
        )

        # The customer path must retain and expose the schema rejection,
        # rather than discard it as a generic execution failure.
        assert status in {201, 202}, (
            f"IT-77R2S2 [{submission_path}]: retain the schema rejection "
            "as the submitted report's retrievable validation result; "
            f"got HTTP {status}: {response_body!r}."
        )
        assert response_body["customer_account_id"] == account_id
        cycle_id = response_body["validation_cycle_id"]

        deadline = time.monotonic() + 30
        while True:
            retrieved = context.request.get(
                base + f"/validation-cycles/{cycle_id}?" + query
            )
            assert retrieved.status == 200
            detail = retrieved.json()
            if (
                detail.get("current_result") is not None
                or detail["cycle"]["state"] != "pending"
                or time.monotonic() >= deadline
            ):
                break
            time.sleep(0.1)

        result = detail.get("current_result")
        assert result is not None, (
            f"IT-77R2S2 [{submission_path}]: the customer must be able "
            "to retrieve the recorded schema-rejection result."
        )
        run = result["validation_run"]
        assert run["source_sha256"] == digest
        assert run["package_name"] == package_name
        assert run["schema"]["well_formed"] is True
        assert run["schema"]["schema_valid"] is False
        assert run["schema"]["findings"] == expected_findings
        assert run["data_validation_stage"] == "NOT_RUN_SCHEMA_GATE"
        assert run["passed"] is False
        assert run["coverage"]["evaluated_rule_ids"] == []

        saved_run = context.request.get(
            base + "/validation-runs/" + run["run_id"]
        )
        assert saved_run.status == 200
        assert saved_run.json() == run

        if submission_path == "customer-account-browser":
            # Confirm the real result page is reachable for the submitted
            # cycle. Do not prescribe new UI text or lifecycle policy here.
            result_navigation = page.goto(
                base + "/validation/?" + urlencode(
                    {
                        "customer_account_id": account_id,
                        "validation_cycle_id": cycle_id,
                    }
                ),
                wait_until="domcontentloaded",
            )
            assert result_navigation is not None
            assert result_navigation.status == 200
            expect(
                page.locator(
                    f'[data-validation-cycle-id="{cycle_id}"]'
                )
            ).to_be_visible()

        assert state["evaluator_spy"].call_count == 0
    finally:
        context.close()
        assert SOURCE_XML.read_bytes() == source_bytes