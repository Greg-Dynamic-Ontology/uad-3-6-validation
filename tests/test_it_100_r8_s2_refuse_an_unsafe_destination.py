"""IT-100R8S2. Never transmit reports or credentials outside approved QA."""
import httpx
import pytest

from app import railway_worker


QA_ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"


@pytest.mark.parametrize("destination", [
    pytest.param("https://dynamicontology.com/uad", id="production"),
    pytest.param("https://dynamicontology.com/uad-qa-preview", id="similar-prefix"),
    pytest.param("http://dynamicontology.com/uad-qa", id="plaintext"),
    pytest.param("https://unapproved.invalid/uad-qa", id="unapproved-host"),
])
@pytest.mark.parametrize("stage", ["configured", "submission-redirect", "result-redirect"])
def test_refuse_unsafe_destination_before_transmission(tmp_path, monkeypatch, destination, stage):
    unsafe_endpoint = destination + "/validation-cycles"
    if stage == "configured":
        monkeypatch.setattr(railway_worker, "_ENDPOINT", unsafe_endpoint)

    calls = []

    def host(request):
        calls.append((request.method, str(request.url).split("?")[0]))
        if stage == "result-redirect" and request.method == "POST":
            return httpx.Response(201, json={"customer_account_id": "qa-client",
                                             "validation_cycle_id": "cycle-17"})
        return httpx.Response(307, headers={"Location": unsafe_endpoint})

    token = "synthetic-qa-only-token"
    xml = "<MESSAGE>synthetic-private-report</MESSAGE>"
    worker = railway_worker.CampaignWorker(tmp_path / "worker.sqlite3", token, httpx.MockTransport(host))
    result = worker.run_hosted_case(case_id="case-17", customer_account_id="qa-client",
                                    package_name="case-17.xml", xml_text=xml)

    expected = {
        "configured": [],
        "submission-redirect": [("POST", QA_ENDPOINT)],
        "result-redirect": [("POST", QA_ENDPOINT), ("GET", QA_ENDPOINT + "/cycle-17")],
    }
    assert calls == expected[stage]
    assert result["case_id"] == "case-17"
    assert result["status"] == "BLOCKED"
    assert result.get("target_check") == "BLOCKED"
    assert result["reason"].strip()
    assert token not in str(result)
    assert "synthetic-private-report" not in str(result)
