"""IT-97R1S2: Distinguish customer review and billing from internal operations."""

from app.services import customer_accounts


def test_distinguish_customer_review_and_billing_from_internal_operations():
    expected = {
        "appraisal_reviewer": "Review assigned appraisal results",
        "billing_administrator": "Manage customer purchases and invoices",
        "customer_support": "Investigate customer account issues",
        "financial_operator": "Reconcile transactions and handle refunds",
        "validation_operator": "Investigate overdue validation cycles",
        "access_administrator": "Administer approved access assignments",
        "auditor": "Inspect authorized audit records read-only",
    }

    catalog = customer_accounts.list_human_personas()

    assert {code: catalog.get(code) for code in expected} == expected
