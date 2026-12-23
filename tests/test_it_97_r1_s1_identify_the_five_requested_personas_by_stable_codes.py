"""IT-97R1S1: Identify the five requested personas by stable codes."""

from app.services import customer_accounts


def test_identify_the_five_requested_personas_by_stable_codes():
    expected = {
        "appraiser": "Prepare and validate appraisal reports",
        "developer": "Develop and diagnose UAD software",
        "qa_staff": "Test UAD software",
        "amc_administrator": "Manage an AMC roster and sponsorships",
        "lender_administrator": "Manage a lender roster and sponsorships",
    }

    catalog = customer_accounts.list_human_personas()

    assert len(catalog) == 12
    assert {code: catalog.get(code) for code in expected} == expected
