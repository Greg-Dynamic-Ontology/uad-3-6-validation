"""IT-66R2S2: an API submission passes and closes its new cycle.

Uses the running local application, genuine browser sign-in, the existing
controlled report, and the production validation engine. No results are mocked.
Fixture/sign-in failures are prerequisites, not evidence of behavioral RED.
Run with --headed -s. Created cycle evidence is retained.
"""

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from tests.it64_live_auth import visible_sign_in_required, session_state, sign_in

from playwright.sync_api import Browser, expect


ROOT = Path(__file__).resolve().parents[1]


def _identity(record, key):
    value = record.get(key)
    assert isinstance(value, str) and value.strip(), f"Missing identity: {key}"
    return value


def _time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None, "Recorded time needs a timezone."
    return parsed


def _coverage(result):
    schema = result["schema"]
    schema_signature = tuple(schema[key] for key in ("version", "sha256", "source_document"))
    sets = result["constraint_sets"]
    assert isinstance(sets, list) and sets, "Passing must identify nonempty governed coverage."
    keys = ("constraint_set_id", "version", "source_document", "source_sha256")
    signatures = [tuple(_identity(item, key) for key in keys) for item in sets]
    assert len(signatures) == len(set(signatures)), "Coverage contains duplicate entries."
    return schema_signature, sorted(signatures)


def test_it_66_r2_s2_closes_new_cycle_on_first_passing_result(
    browser: Browser, pytestconfig,
) -> None:
    visible_sign_in_required(pytestconfig)
    base = os.environ.get("UAD_IT66_BASE_URL", "http://localhost:4000").rstrip("/")
    origin = urlsplit(base)
    assert origin.scheme == "http" and origin.hostname in {"localhost", "127.0.0.1"}, (
        "SETUP: use the local development application."
    )
    context = browser.new_context(storage_state={"cookies": [], "origins": []})
    report_path = None
    original = None
    try:
        health = context.request.get(base + "/health", timeout=10000)
        assert health.status == 200, "SETUP: keep the local UAD server running."

        manifest_path = Path(os.environ.get(
            "UAD_IT66_PASSING_CASE", str(ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json")
        )).expanduser().resolve()
        assert manifest_path.is_file(), (
            f"Setup: supply a reviewed passing report and coverage manifest: {manifest_path}. "
            "See this test's docstring; do not invent a passing fixture."
        )
        case = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        report_path = (manifest_path.parent / case["report_path"]).resolve()
        original = report_path.read_bytes()
        digest = sha256(original).hexdigest()
        assert digest == case["report_sha256"], "Controlled report changed from its reviewed digest."
        # Validate the Given independently before making a lifecycle request.
        # This reference run is not evidence that the API ran the engine.
        from app.models.validation import ValidationRequest
        from app.services.account_cycle_validation import current_coverage
        from app.services.validation import ValidationService

        payload_text = original.decode("utf-8")
        assert payload_text.encode("utf-8") == original
        selected = current_coverage()
        expected_coverage = _coverage(case)
        assert _coverage(selected) == expected_coverage, (
            "SETUP: selected coverage differs from the passing-case manifest."
        )
        reference = ValidationService().validate(ValidationRequest(
            package_name=report_path.name, xml_text=payload_text,
        )).model_dump(mode="json", by_alias=True)
        assert reference["processing_status"] == "completed", "SETUP: fixture processing failed."
        assert reference["schema"]["schema_valid"] is True, "SETUP: fixture fails the XSD."
        assert reference["coverage"]["complete"] is True, "SETUP: fixture coverage is incomplete."
        assert not reference["findings"] and not reference["schema"]["findings"], (
            "SETUP: the controlled report no longer passes selected coverage; "
            "review the fixture before treating this as a lifecycle RED."
        )
        assert current_coverage() == selected, "SETUP: coverage changed during fixture check."
        profile_path = Path(os.environ.get(
            "UAD_IT66_CUSTOMER_PROFILE", str(ROOT / "tests/fixtures/it_64/r1/s1/customer-profile.json")
        )).expanduser()
        profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
        account_id = _identity(profile, "customer_account_id")
        account_query = urlencode({"customer_account_id": account_id})
        context.close()
        context = browser.new_context(storage_state=session_state(profile, base))
        context.set_default_timeout(30000)
        page = context.new_page()
        sign_in(page, profile, base)
        authenticated = context.request.get(base + "/account/context")
        assert authenticated.status == 200, "Setup: real sign-in must return a linked account identity."
        identity = authenticated.json()
        assert identity["user_account_id"] == profile["user_account_id"]
        assert any(a["customer_account_id"] == account_id and a["can_validate"] for a in identity["accounts"])
        inventory = context.request.get(base + "/validation-cycles?" + account_query)
        assert inventory.status == 200
        before_ids = {c["validation_cycle_id"] for c in inventory.json()["cycles"]}
        store = Path(os.environ.get(
            "UAD_CUSTOMER_STORE", str(ROOT / "data/customer-validation.sqlite3")
        )).resolve()
        assert store.is_file(), "SETUP: running application's customer store is missing."
        with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True) as db:
            stored_ids = {r[0] for r in db.execute(
                "SELECT validation_cycle_id FROM account_validation_cycles WHERE customer_account_id=?",
                (account_id,),
            )}
            assert stored_ids == before_ids, "SETUP: API and local store inventories differ."
            credits = db.execute(
                "SELECT COALESCE(SUM(remaining),0) FROM cv_credit_lots WHERE account_id=?",
                (account_id,),
            ).fetchone()[0]
            assert credits > 0, "SETUP: an existing development validation credit is required."
        started = datetime.now(timezone.utc)
        created = context.request.post(
            base + "/validation-cycles?" + account_query,
            data={"customer_account_id": account_id, "package_name": report_path.name,
                  "xml_text": payload_text},
            headers={"Idempotency-Key": "IT-66R2S2-" + uuid4().hex},
            timeout=120000,
        )
        assert created.status in {201, 202}, (
            f"IT-66R2S2 requires accepted cycle submission; got HTTP {created.status}. "
            "Check authorization/credit prerequisites if the request was denied."
        )
        creation = created.json()
        cycle_id = _identity(creation, "validation_cycle_id")
        assert creation["customer_account_id"] == account_id and cycle_id not in before_ids
        detail_url = base + f"/validation-cycles/{cycle_id}?" + account_query
        deadline = time.monotonic() + 120
        while True:
            response = context.request.get(detail_url)
            assert response.status == 200, "Accepted cycle must be retrievable."
            saved = response.json()
            if saved["cycle"]["state"] != "pending" or time.monotonic() >= deadline:
                break
            time.sleep(0.25)
        cycle = saved["cycle"]
        assert cycle["state"] == "passed-and-closed", (
            "IT-66R2S2 requires the first actionable pass to close the pending cycle directly."
        )
        assert cycle["validation_cycle_id"] == cycle_id
        assert cycle["customer_account_id"] == account_id
        assert cycle["actor_id"] == profile["user_account_id"]
        assert len(saved["submissions"]) == len(saved["attempts"]) == 1
        submission, attempt = saved["submissions"][0], saved["attempts"][0]
        submission_id = _identity(submission, "validation_submission_id")
        attempt_id = _identity(attempt, "validation_attempt_id")
        assert submission["validation_cycle_id"] == attempt["validation_cycle_id"] == cycle_id
        assert attempt["validation_submission_id"] == submission_id
        assert submission["integrity_digest"] == digest
        assert _identity(submission, "artifact_reference")
        assert started <= _time(submission["accepted_at"]) <= _time(attempt["started_at"])
        result = saved["current_result"]
        result_id = _identity(result, "validation_result_id")
        assert result["validation_cycle_id"] == cycle_id
        assert result["validation_submission_id"] == submission_id
        assert result["validation_attempt_id"] == attempt_id
        assert result["actionable"] is True and result["passed"] is True
        assert cycle["current_validation_result_id"] == result_id
        assert _time(result["completed_at"]) >= _time(attempt["started_at"])
        assert _coverage(result) == expected_coverage, "Passing claim must match the reviewed selected coverage."
        run = result["validation_run"]
        run_id = _identity(run, "run_id")
        assert run_id != reference["run_id"], "The API must execute its own validation run."
        assert attempt["state"] == "completed"
        assert run["package_name"] == report_path.name
        assert run["source_sha256"] == digest
        assert run["processing_status"] == "completed"
        assert run["schema"]["well_formed"] is True
        assert run["schema"]["schema_valid"] is True
        assert run["schema"]["findings"] == []
        assert result["findings"] == []
        assert run["coverage"]["complete"] is True
        assert run["schema"]["sha256"] == case["schema"]["sha256"]
        assert run["schema"]["schema_version"] == case["schema"]["version"]
        assert result["evaluation_scope"] == selected["evaluation_scope"]
        assert result["constraint_sets"] == selected["constraint_sets"]
        assert run["coverage"]["constraint_set"]["sha256"] == case["constraint_sets"][0]["source_sha256"]
        assert sorted(set(run["coverage"]["evaluated_rule_ids"])) == selected["constraint_sets"][0]["evaluated_rule_ids"]
        assert result["validation_run_id"] == run_id
        assert run["findings"] == [], "A passing lifecycle result must not conceal production findings."
        assert all(run["summary"][key] == 0 for key in ("info", "warning", "error", "critical", "fatal"))
        assert _time(run["created_at"]) >= started
        retrieved_run = context.request.get(base + f"/validation-runs/{run_id}")
        assert retrieved_run.status == 200 and retrieved_run.json() == run
        history = saved["history"]
        transitions = [(e.get("previous_state"), e["current_state"])
                       for e in history if "current_state" in e]
        assert transitions == [(None, "pending"), ("pending", "passed-and-closed")], (
            "The first passing result must close the pending cycle directly."
        )
        with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True) as db:
            for table, expected in (("cv_cycles", cycle), ("cv_attempts", attempt), ("cv_results", result)):
                rows = db.execute(f"SELECT document FROM {table} WHERE cycle_id=?", (cycle_id,)).fetchall()
                assert len(rows) == 1 and json.loads(rows[0][0]) == expected
            rows = db.execute("SELECT document,content FROM cv_submissions WHERE cycle_id=?", (cycle_id,)).fetchall()
            assert len(rows) == 1
            assert json.loads(rows[0][0]) == submission and bytes(rows[0][1]) == original
            events = [(kind, json.loads(document)) for kind, document in db.execute(
                "SELECT kind,document FROM cv_events WHERE cycle_id=? ORDER BY event_id", (cycle_id,)
            )]
            assert [e for kind, e in events if kind == "history"] == saved["history"]
            assert [e for kind, e in events if kind == "credit"] == saved["credit_lifecycle_events"]
        billable = [e for e in saved["credit_lifecycle_events"]
                    if e.get("event_type") == "billable_validation_service_delivered"]
        assert len(billable) == 1
        assert billable[0]["validation_cycle_id"] == cycle_id
        assert billable[0]["validation_result_id"] == result_id
        assert billable[0]["previous_state"] == "pending"
        assert billable[0]["current_state"] == "passed-and-closed"
        assert billable[0]["billable_validation_service_delivered"] is True
        assert cycle["billable_validation_service_delivered"] is True
        # Retrieve through a fresh page navigation, not a submit-response-only UI.
        response = page.goto(base + "/validation/?" + urlencode({
            "customer_account_id": account_id, "validation_cycle_id": cycle_id,
        }), wait_until="domcontentloaded")
        assert response is not None and response.status == 200
        panel = page.locator(f'[data-validation-cycle-id="{cycle_id}"][data-cycle-state="passed-and-closed"]')
        expect(panel).to_be_visible(timeout=15000)
        expect(panel).to_contain_text(re.compile(r"passed", re.I))
        expect(panel).to_contain_text(report_path.name)
        for identifier in (cycle_id, submission_id, attempt_id, run_id, result_id):
            expect(panel).to_contain_text(identifier)
        expect(panel).to_contain_text(case["schema"]["version"])
        for covered in case["constraint_sets"]:
            expect(panel).to_contain_text(covered["constraint_set_id"])
            expect(panel).to_contain_text(covered["version"])
        again = context.request.get(detail_url)
        assert again.status == 200 and again.json() == saved, "Viewing a closed result must not change its lifecycle."
        inventory = context.request.get(base + "/validation-cycles?" + account_query)
        assert inventory.status == 200
        after_ids = [c["validation_cycle_id"] for c in inventory.json()["cycles"]]
        assert len(after_ids) == len(set(after_ids))
        assert set(after_ids) == before_ids | {cycle_id}
    finally:
        context.close()
        if report_path is not None and original is not None:
            assert report_path.read_bytes() == original, "Controlled report bytes were changed."
