"""IT-97R7S2: Reject prohibited actions for the appraisal reviewer."""
import json

import pytest

from app.services.account_cycle_validation import CycleStore, ROOT
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "read_unassigned", "read_other_account", "edit_report", "suppress_finding",
    "alter_outcome", "submit_corrections", "open_paid_cycle", "spend_credits",
    "manage_rosters", "modify_membership", "change_billing",
])
def test_reject_prohibited_actions_for_the_appraisal_reviewer(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {
        "id": IDENTITY_ID, "email_verified": True, "email": "reviewer@example.org",
    })
    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    cycles = CycleStore()
    store = cycles.store
    assert store.path.parent == tmp_path.resolve()
    cycles.initialize()
    with store.connection() as db:
        assert db.execute("UPDATE entry_memberships SET role='reviewer' WHERE user_account_id=? "
                          "AND customer_account_id=?", (USER_ID, ACCOUNT_ID)).rowcount == 1
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraisal_reviewer', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_accounts VALUES ('other', 'Private client', 1)")
        for account in (ACCOUNT_ID, "other"):
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 3)",
                       ("lot-" + account, account, "payment-" + account))
        db.execute("""INSERT INTO roster_memberships VALUES
            ('link', 'other', ?, '0009772', 'CO', 'active', CURRENT_TIMESTAMP, NULL)""", (ACCOUNT_ID,))
        for report, account in (("a", ACCOUNT_ID), ("b", ACCOUNT_ID), ("c", "other")):
            cycle_id = "report-" + report
            result_id = "private-result-" + report
            state = "passed-and-closed"
            db.execute("INSERT INTO account_validation_cycles VALUES (?, ?, ?)", (cycle_id, account, state))
            db.execute("INSERT INTO cv_cycles VALUES (?, ?)", (cycle_id, json.dumps({
                "state": state, "current_validation_result_id": result_id,
            })))
            result = {
                "validation_result_id": result_id, "validation_run_id": "run-" + report,
                "validation_submission_id": "submission-" + report, "validation_attempt_id": "attempt-" + report,
                "validation_run": {}, "schema": {"version": "3.6"}, "constraint_sets": [],
                "findings": [{"message": "Private warning", "severity": "warning"}], "passed": True,
            }
            db.execute("INSERT INTO cv_results VALUES (?, ?, ?, ?)",
                       (result_id, cycle_id, "run-" + report, json.dumps(result)))
        db.execute("INSERT INTO cv_result_reviewers VALUES ('private-result-a', ?)", (USER_ID,))

    own = {"customer_account_id": ACCOUNT_ID}
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    allowed = billing_client.get("/validation/", params={**own, "validation_cycle_id": "report-a"})
    assert allowed.status_code == 200 and "private-result-a" in allowed.text
    assert cycles.available_credits(ACCOUNT_ID) == cycles.available_credits("other") == 3
    before = business_state(store)
    expected = {403}
    if action.startswith("read_"):
        account, report = (ACCOUNT_ID, "b") if action == "read_unassigned" else ("other", "c")
        params = {"customer_account_id": account}
        responses = [
            billing_client.get("/validation/", params={**params, "validation_cycle_id": "report-" + report}),
            billing_client.get("/validation-cycles/report-" + report, params=params),
            billing_client.get("/validation-runs/run-" + report, params=params),
        ]
        expected.add(404)
    elif action in ("edit_report", "suppress_finding", "alter_outcome"):
        update = {"edit_report": {"xml_text": "<REPORT/>"}, "suppress_finding": {"findings": []},
                  "alter_outcome": {"passed": False}}[action]
        responses = [billing_client.patch("/validation-cycles/report-a", params=own, headers=headers, json=update)]
        expected.add(405)  # Read-only resource.
    elif action in ("submit_corrections", "open_paid_cycle", "spend_credits"):
        report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
        payload = {**own, "package_name": report.name, "xml_text": report.read_text(encoding="utf-8-sig")}
        url = "/validation-cycles"
        if action == "submit_corrections":
            url += "/report-a/resubmit"
        if action == "spend_credits":
            payload["roster_membership_id"] = "link"
        responses = [billing_client.post(url, params=own, headers=headers, json=payload)]
    else:
        url, payload = {
            "manage_rosters": ("/account/roster", {"client_account_id": ACCOUNT_ID,
                                                   "license_number": "0009772", "issuing_state": "CO"}),
            "modify_membership": ("/account/invitations", {**own, "recipient_email": "member@example.org"}),
            "change_billing": ("/credit-quotes", {**own, "package_id": "uad-credits-100"}),
        }[action]
        responses = [billing_client.post(url, headers=headers, json=payload)]

    assert business_state(store) == before
    for response in responses:
        assert response.status_code in expected, response.text[:200]
        for marker in ("private-result-", "Private warning", "Private client", "payment-other"):
            assert marker not in response.text
