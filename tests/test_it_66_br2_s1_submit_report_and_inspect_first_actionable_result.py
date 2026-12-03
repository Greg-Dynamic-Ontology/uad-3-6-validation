"""IT-66BR2S1: browser upload through the real validation lifecycle.

Feature: features/IT-66BR2-integrate-account-authorized-report-validation.feature

Requires:
* Running local application using the prepared customer store.
* Prepared customer identity with validation permission.
* One existing development validation credit.
* Interactive sign-in in the browser opened by this test.

No authentication, API responses, validation results, or persistence are mocked.
Only a temporary report copy is modified. Created lifecycle evidence is retained.
Run without concurrent submissions for the designated test account.
"""

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from lxml import etree
import pytest
from playwright.sync_api import (
    TimeoutError as BrowserTimeout,
    expect,
    sync_playwright,
)


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT
    / "specs/fannie-mae/Appendix D-1 SF1_Appraisal"
    / "SF1_Appraisal_v1.4.xml"
)
RULE_ID = "UAD1001"
ROW_ID = "0100.0007"


def _read_db(store):
    return sqlite3.connect(
        store.as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    )


def _cycle_ids(store, account_id):
    with _read_db(store) as db:
        return {
            row[0]
            for row in db.execute(
                "SELECT validation_cycle_id "
                "FROM account_validation_cycles "
                "WHERE customer_account_id=?",
                (account_id,),
            )
        }


def _get_json(context, url):
    response = context.request.get(url, timeout=30000)
    assert response.status == 200, (
        f"Expected successful retrieval; got HTTP {response.status}."
    )
    return response.json()


def _timestamp(value):
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None, "Recorded times must include a time zone."
    return parsed


def _finding_signature(finding):
    """Compare governed meaning, excluding generated finding identities."""
    names = (
        "rule_id",
        "row_id",
        "severity",
        "data_location",
        "nearest_existing_ancestor",
        "primary_data_element",
        "property_affected",
        "violation_kind",
        "expected_condition",
        "finding",
        "source",
    )
    signature = {name: finding.get(name) for name in names}
    # Separate engine runs ingest their sources at different times. Preserve
    # every source-identity field, but validate rather than compare that time.
    source = dict(finding["source"])
    _timestamp(source.pop("ingestion_timestamp"))
    signature["source"] = source
    return signature


def _controlled_report(tmp_path):
    assert SOURCE.is_file(), "SETUP: the published SF1 source is missing."
    source_bytes = SOURCE.read_bytes()
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        remove_blank_text=False,
    )
    root = etree.fromstring(source_bytes, parser)
    namespace = etree.QName(root).namespace
    assert namespace, "SETUP: the source must be namespace-qualified UAD XML."
    ns = {"m": namespace}

    subjects = root.xpath(
        ".//m:PROPERTY[@ValuationUseType='SubjectProperty']",
        namespaces=ns,
    )
    assert subjects, "SETUP: the source has no subject PROPERTY."
    addresses = subjects[0].findall("m:ADDRESS", ns)
    assert len(addresses) == 1, "SETUP: expected one subject ADDRESS."
    lines = addresses[0].findall("m:AddressLineText", ns)
    assert len(lines) == 1, "SETUP: expected one subject AddressLineText."

    # Change a temporary copy only. Preserve namespace prefixes and other data.
    addresses[0].remove(lines[0])
    content = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
    upload = tmp_path / f"it66br2s1-{uuid4().hex}.xml"
    upload.write_bytes(content)
    return upload, content, source_bytes


def _reference_result(content, package_name):
    """Run the real engine independently; never substitute it for the API."""
    from app.models.validation import ValidationRequest
    from app.services.account_cycle_validation import current_coverage
    from app.services.validation import ValidationService

    coverage = current_coverage()
    reference = ValidationService().validate(
        ValidationRequest(
            package_name=package_name,
            xml_text=content.decode("utf-8"),
        )
    ).model_dump(mode="json", by_alias=True)

    assert reference["processing_status"] == "completed", (
        "SETUP: the controlled report must be ingestible and fully evaluated "
        "for the selected coverage before testing browser integration."
    )
    matches = [
        finding
        for finding in reference["findings"]
        if finding.get("rule_id") == RULE_ID
        and finding.get("row_id") == ROW_ID
    ]
    assert len(matches) == 1, (
        "SETUP: the controlled report must produce exactly one "
        "UAD1001 / 0100.0007 finding."
    )
    finding = matches[0]
    assert finding["primary_data_element"] == "AddressLineText"
    assert finding["property_affected"] == "Subject"
    assert finding["violation_kind"] == "MissingRequiredValue"
    assert finding["data_location"]
    assert finding["nearest_existing_ancestor"]
    assert reference["source_sha256"] == sha256(content).hexdigest()
    assert current_coverage() == coverage, (
        "SETUP: governed coverage changed during reference validation."
    )
    return coverage, finding


@pytest.mark.explicit_playwright
def test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result(
    tmp_path,
):
    base = os.environ.get(
        "UAD_IT66_BASE_URL", "http://localhost:4000"
    ).rstrip("/")
    origin = urlsplit(base)
    assert origin.hostname in {"localhost", "127.0.0.1"}, (
        "SETUP: this test is restricted to the local development application."
    )

    profile_path = Path(
        os.environ.get(
            "UAD_IT66_CUSTOMER_PROFILE",
            str(ROOT / "tests/fixtures/it_64/r1/s1/customer-profile.json"),
        )
    ).resolve()
    store = Path(
        os.environ.get(
            "UAD_CUSTOMER_STORE",
            str(ROOT / "data/customer-validation.sqlite3"),
        )
    ).resolve()
    assert profile_path.is_file(), "SETUP: prepared customer profile missing."
    assert store.is_file(), "SETUP: running application's customer store missing."

    profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    account_id = profile["customer_account_id"]
    user_id = profile["user_account_id"]
    query = urlencode({"customer_account_id": account_id})

    # Explicit prerequisites: do not silently provision credits or memberships.
    with _read_db(store) as db:
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"account_validation_cycles", "cv_credit_lots"} <= tables, (
            "SETUP: initialize the dedicated development customer store."
        )
        credits = db.execute(
            "SELECT COALESCE(SUM(remaining),0) FROM cv_credit_lots "
            "WHERE account_id=?",
            (account_id,),
        ).fetchone()[0]
        assert credits > 0, (
            "SETUP: this scenario requires an existing development credit."
        )

    upload, content, original_source = _controlled_report(tmp_path)
    digest = sha256(content).hexdigest()
    expected_coverage, expected_finding = _reference_result(content, upload.name)

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=False)
            context = browser.new_context()
            context.set_default_timeout(30000)
            page = context.new_page()
            try:
                health = context.request.get(base + "/health", timeout=10000)
                assert health.status == 200, "SETUP: application is unavailable."

                page.goto(
                    base + "/login",
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                try:
                    page.wait_for_url(
                        lambda url: urlsplit(url).hostname
                        == profile["hosted_sign_in_hostname"],
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                    print(
                        "\nComplete sign-in as the prepared test user in this "
                        "browser within three minutes. The test will upload "
                        "the report automatically; do not upload it yourself.",
                        flush=True,
                    )
                    page.wait_for_url(
                        lambda url: (
                            urlsplit(url).scheme == origin.scheme
                            and urlsplit(url).netloc == origin.netloc
                            and urlsplit(url).path
                            not in {"/login", "/auth/callback"}
                        ),
                        wait_until="domcontentloaded",
                        timeout=180000,
                    )
                except BrowserTimeout:
                    pytest.fail(
                        "SETUP: real hosted sign-in did not complete. "
                        "This is not the scenario's behavioral RED.",
                        pytrace=False,
                    )

                identity = _get_json(context, base + "/account/context")
                assert identity["user_account_id"] == user_id, (
                    "SETUP: sign in as the prepared test user."
                )
                account = next(
                    (
                        item
                        for item in identity["accounts"]
                        if item["customer_account_id"] == account_id
                    ),
                    None,
                )
                assert account and account["can_validate"], (
                    "SETUP: the test customer must have validation permission."
                )
                assert identity["operating_mode"] != "demo"

                before = _cycle_ids(store, account_id)
                inventory = _get_json(
                    context, base + "/validation-cycles?" + query
                )
                assert {
                    row["validation_cycle_id"] for row in inventory["cycles"]
                } == before, "SETUP: API and local store inventories differ."

                posts = []

                def observe(request):
                    parsed = urlsplit(request.url)
                    if (
                        parsed.scheme == origin.scheme
                        and parsed.netloc == origin.netloc
                        and parsed.path.rstrip("/") == "/validation-cycles"
                        and request.method == "POST"
                    ):
                        # Retain no headers, cookies, tokens, or request bodies.
                        posts.append(parsed.path)

                page.on("request", observe)
                page.goto(
                    base + "/validation/?" + query,
                    wait_until="domcontentloaded",
                )
                expect(page.locator("#authenticated-user")).to_have_attribute(
                    "data-user-account-id", user_id
                )
                expect(
                    page.locator("#selected-customer-account")
                ).to_have_attribute("data-customer-account-id", account_id)
                page.get_by_role(
                    "button", name="New validation cycle", exact=True
                ).click()
                chooser = page.get_by_label("Appraisal XML report", exact=True)
                expect(chooser).to_be_visible()
                chooser.set_input_files(str(upload))
                submit = page.get_by_role(
                    "button", name="Validate Appraisal", exact=True
                )
                expect(submit).to_be_enabled()
                assert _cycle_ids(store, account_id) == before
                assert not posts, "Preparing an upload must not create a cycle."

                requested_at = datetime.now(timezone.utc)

                def is_submission(response):
                    parsed = urlsplit(response.url)
                    return (
                        parsed.scheme == origin.scheme
                        and parsed.netloc == origin.netloc
                        and parsed.path.rstrip("/") == "/validation-cycles"
                        and response.request.method == "POST"
                    )

                captured_submissions = []

                def capture_submission(route):
                    if route.request.method != "POST":
                        route.continue_()
                        return
                    # Forward the actual browser request once, preserving its
                    # cookies, payload, and idempotency key. Read the real body
                    # before the page receives it and navigates away.
                    upstream = route.fetch(timeout=180000, max_redirects=0)
                    captured_submissions.append(
                        (upstream.status, upstream.body())
                    )
                    route.fulfill(response=upstream)

                def submission_url(url):
                    parsed = urlsplit(url)
                    return (
                        parsed.scheme == origin.scheme
                        and parsed.netloc == origin.netloc
                        and parsed.path.rstrip("/") == "/validation-cycles"
                    )

                page.route(submission_url, capture_submission)
                try:
                    with page.expect_response(
                        is_submission, timeout=180000
                    ) as response_info:
                        submit.click()
                    response = response_info.value
                finally:
                    page.unroute(submission_url, capture_submission)

                assert len(captured_submissions) == 1, (
                    "Exactly one real submission response must be captured."
                )
                status, body = captured_submissions[0]
                assert response.status == status
                assert status in {201, 202}, (
                    "The browser's authorized upload must be accepted; "
                    f"got HTTP {status}."
                )
                accepted = json.loads(body)
                cycle_id = accepted["validation_cycle_id"]
                assert accepted["customer_account_id"] == account_id
                assert cycle_id not in before
                print(f"\nCreated test cycle: {cycle_id}", flush=True)

                result_section = page.locator(
                    f'[data-validation-cycle-id="{cycle_id}"]'
                )
                expect(result_section).to_be_visible(timeout=180000)
                expect(result_section).to_have_attribute(
                    "data-cycle-state", "open", timeout=180000
                )

                detail = _get_json(
                    context,
                    base + "/validation-cycles/" + cycle_id + "?" + query,
                )
                observed_at = datetime.now(timezone.utc)
                cycle = detail["cycle"]
                assert cycle["validation_cycle_id"] == cycle_id
                assert cycle["customer_account_id"] == account_id
                assert cycle["actor_id"] == user_id
                assert cycle["state"] == "open"
                assert len(detail["submissions"]) == 1
                assert len(detail["attempts"]) == 1

                submission = detail["submissions"][0]
                attempt = detail["attempts"][0]
                result = detail["current_result"]
                assert result is not None, "An actionable result must be saved."

                submission_id = submission["validation_submission_id"]
                attempt_id = attempt["validation_attempt_id"]
                run_id = result["validation_run_id"]
                assert all((cycle_id, submission_id, attempt_id, run_id))
                assert len({cycle_id, submission_id, attempt_id, run_id}) == 4
                assert submission["validation_cycle_id"] == cycle_id
                assert submission["integrity_digest"] == digest
                assert submission["artifact_reference"]
                assert attempt["validation_cycle_id"] == cycle_id
                assert attempt["validation_submission_id"] == submission_id
                assert attempt["state"] == "completed"
                assert result["validation_cycle_id"] == cycle_id
                assert result["validation_submission_id"] == submission_id
                assert result["validation_attempt_id"] == attempt_id
                assert result["actionable"] is True
                assert result["passed"] is False
                assert cycle["current_validation_result_id"] == (
                    result["validation_result_id"]
                )
                assert (
                    requested_at
                    <= _timestamp(cycle["created_at"])
                    <= _timestamp(submission["accepted_at"])
                    <= _timestamp(attempt["started_at"])
                    <= _timestamp(result["completed_at"])
                    <= observed_at
                )

                transitions = [
                    (event.get("previous_state"), event["current_state"])
                    for event in detail["history"]
                    if "current_state" in event
                ]
                assert transitions == [(None, "pending"), ("pending", "open")]

                run = _get_json(
                    context, base + "/validation-runs/" + run_id
                )
                assert run == result["validation_run"]
                assert run["run_id"] == run_id
                assert run["package_name"] == upload.name
                assert run["source_sha256"] == digest
                assert run["processing_status"] == "completed"
                assert run["schema"]["well_formed"] is True
                assert run["coverage"]["complete"] is True

                for field in ("schema", "constraint_sets", "evaluation_scope"):
                    assert result[field] == expected_coverage[field]
                assert run["schema"]["sha256"] == result["schema"]["sha256"]
                assert run["schema"]["schema_version"] == (
                    result["schema"]["version"]
                )
                coverage = result["constraint_sets"][0]
                assert run["coverage"]["constraint_set"]["sha256"] == (
                    coverage["source_sha256"]
                )
                assert sorted(set(run["coverage"]["evaluated_rule_ids"])) == (
                    coverage["evaluated_rule_ids"]
                )

                matches = [
                    finding
                    for finding in run["findings"]
                    if finding.get("rule_id") == RULE_ID
                    and finding.get("row_id") == ROW_ID
                ]
                assert len(matches) == 1
                finding = matches[0]
                assert _finding_signature(finding) == (
                    _finding_signature(expected_finding)
                )
                assert finding in result["findings"]

                expect(result_section).to_contain_text(cycle_id)
                expect(result_section).to_contain_text(submission_id)
                expect(result_section).to_contain_text(attempt_id)
                expect(result_section).to_contain_text(run_id)
                visible_finding = result_section.locator("li").filter(
                    has=page.get_by_text(RULE_ID, exact=True)
                )
                expect(visible_finding).to_have_count(1)
                expect(visible_finding).to_be_visible()
                expect(visible_finding).to_contain_text(finding["finding"])
                expect(visible_finding).to_contain_text(
                    finding["data_location"]
                )
                expect(result_section).to_contain_text(
                    result["schema"]["version"]
                )
                for constraint_set in result["constraint_sets"]:
                    expect(result_section).to_contain_text(
                        constraint_set["constraint_set_id"]
                    )
                    expect(result_section).to_contain_text(
                        constraint_set["version"]
                    )

                events = detail["credit_lifecycle_events"]
                assert len(events) == 1
                event = events[0]
                assert event["event_type"] == (
                    "billable_validation_service_delivered"
                )
                assert event["validation_cycle_id"] == cycle_id
                assert event["validation_result_id"] == (
                    result["validation_result_id"]
                )
                assert event["billable_validation_service_delivered"] is True
                assert cycle["billable_validation_service_delivered"] is True
                assert event["previous_state"] == "pending"
                assert event["current_state"] == "open"

                # Independently inspect the running application's durable store.
                with _read_db(store) as db:
                    retained = db.execute(
                        "SELECT document,content FROM cv_submissions "
                        "WHERE cycle_id=?",
                        (cycle_id,),
                    ).fetchall()
                    assert len(retained) == 1
                    assert json.loads(retained[0][0]) == submission
                    assert bytes(retained[0][1]) == content

                    for table, expected in (
                        ("cv_cycles", cycle),
                        ("cv_attempts", attempt),
                        ("cv_results", result),
                    ):
                        rows = db.execute(
                            f"SELECT document FROM {table} WHERE cycle_id=?",
                            (cycle_id,),
                        ).fetchall()
                        assert len(rows) == 1
                        assert json.loads(rows[0][0]) == expected

                    persisted_events = [
                        (kind, json.loads(document))
                        for kind, document in db.execute(
                            "SELECT kind,document FROM cv_events "
                            "WHERE cycle_id=? ORDER BY event_id",
                            (cycle_id,),
                        )
                    ]
                    assert [
                        value for kind, value in persisted_events
                        if kind == "history"
                    ] == detail["history"]
                    assert [
                        value for kind, value in persisted_events
                        if kind == "credit"
                    ] == events

                assert _cycle_ids(store, account_id) == before | {cycle_id}
                assert len(posts) == 1, (
                    "One browser submission must issue one creation request."
                )
            finally:
                context.close()
                browser.close()
    finally:
        assert upload.read_bytes() == content, "The uploaded file changed."
        assert SOURCE.read_bytes() == original_source, (
            "The published source report changed."
        )