"""IT-97R4S2: Authorize individual self-service by role."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from app.services.account_authorization import (
    AuthorizationResult, CustomerAccountActivity as Activity, request_customer_account_activity,
)
from app.services.customer_accounts import (
    CustomerAccount, CustomerAccountMembership, CustomerAccountRole as Role,
)


@pytest.mark.parametrize("required,activity", [
    (Role.OWNER, "request account closure"),
    (Role.BILLING_ADMINISTRATOR, Activity.PURCHASE_VALIDATION_CREDITS),
    (Role.BILLING_ADMINISTRATOR, Activity.VIEW_CREDIT_BALANCES_AND_LEDGER_ACTIVITY),
    (Role.BILLING_ADMINISTRATOR, Activity.VIEW_PAYMENT_REFUND_AND_INVOICE_HISTORY),
    (Role.VALIDATOR, Activity.SUBMIT_REPORTS_AND_MANAGE_VALIDATION_CYCLES),
    (Role.REVIEWER, Activity.VIEW_REPORTS_FINDINGS_AND_CYCLE_HISTORIES),
])
def test_authorize_individual_self_service_by_role(required, activity):
    activity = Activity(activity)
    account = CustomerAccount(
        customer_account_id="solo-97", account_type="solo", status="active",
        is_ownership_boundary=True, is_billing_boundary=True,
        memberships=tuple(
            CustomerAccountMembership("appraiser-97", role, True, "solo-97")
            for role in (Role.OWNER, Role.BILLING_ADMINISTRATOR, Role.VALIDATOR, Role.REVIEWER)
        ),
    )

    def decisions(current):
        return {
            grant.role: request_customer_account_activity(grant, current, activity, Mock()).result
            for grant in current.memberships
        }

    before = decisions(account)
    assert before[required] == AuthorizationResult.ALLOWED
    assert all(result == AuthorizationResult.DENIED
               for role, result in before.items() if role != required)

    revoked = replace(account, memberships=tuple(
        replace(grant, active=False) if grant.role == required else grant
        for grant in account.memberships
    ))
    assert all(result == AuthorizationResult.DENIED for result in decisions(revoked).values())
