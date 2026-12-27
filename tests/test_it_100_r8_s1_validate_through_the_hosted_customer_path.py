"""IT-100R8S1. Drive the customer HTTP workflow on an isolated QA transport."""
import json
from unittest.mock import patch

import httpx
import pytest

from app.railway_worker import CampaignWorker


ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
REPORT = {"customer_account_id": "qa-client", "package_name": "case-17.xml",
          "xml_text": "<MESSAGE><AREA>17</AREA></MESSAGE>"}


@pytest.mark.parametrize("scenario", ["completed", "credit-required", "wrong-cycle",
                                      "wrong-submission", "wrong-package"])
def test_correlate_only_the_hosted_customer_result(tmp_path, scenario):
    calls = []
    run = {"run_id": "host-run", "data_validation_stage": "COMPLETED",
           "package_name": "other.xml" if scenario == "wrong-package" else REPORT["package_name"],
           "findings": [{"finding_id": "host-only-finding"}]}

    def host(request):
        calls.append(request.method)
        assert request.headers["authorization"] == "Bearer synthetic-qa-token"
        assert request.url.params["customer_account_id"] == "qa-client"
        route = str(request.url).split("?")[0]
        if request.method == "POST":
            assert route == ENDPOINT
            assert json.loads(request.content) == REPORT
            if scenario == "credit-required":
                return httpx.Response(402, json={"pending_submission_id": "pending-17"})
            return httpx.Response(201, json={"customer_account_id": "qa-client",
                                             "validation_cycle_id": "cycle-17"})

        assert request.method == "GET"
        assert route == ENDPOINT + "/cycle-17"
        return httpx.Response(200, json={
            "cycle": {"validation_cycle_id": "other" if scenario == "wrong-cycle" else "cycle-17",
                      "current_validation_result_id": "result-17"},
            "submissions": [{"validation_submission_id": "submission-17",
                             "package_name": REPORT["package_name"]}],
            "current_result": {
                "validation_result_id": "result-17",
                "validation_submission_id": "other" if scenario == "wrong-submission" else "submission-17",
                "validation_run": run,
            },
        })

    worker = CampaignWorker(tmp_path / "worker.sqlite3", "synthetic-qa-token", httpx.MockTransport(host))
    with patch("app.services.validation.ValidationService.validate",
               side_effect=AssertionError("No local validation fallback")) as local:
        result = worker.run_hosted_case(case_id="case-17", **REPORT)
        local.assert_not_called()

    assert calls == (["POST"] if scenario == "credit-required" else ["POST", "GET"])
    if scenario == "completed":
        assert result["case_id"] == "case-17"
        assert result["validation_cycle_id"] == "cycle-17"
        assert result["submission_id"] == "submission-17"
        assert result["validation_run"] == run
    else:
        assert result["status"] == "BLOCKED"
        assert result["reason"].strip()
        assert result.get("validation_run") is None
