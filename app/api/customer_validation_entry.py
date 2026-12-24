"""Verified browser entry to account-owned validation; no cycle creation."""

from datetime import datetime, timedelta, timezone
import json
import hashlib
import secrets
import time
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from app.services import customer_invitations as invitations
from html import escape
import os
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from app.adapters.customer_validation_store import CustomerValidationStore
from app.core.service_credentials import (
    MERCHANT_SETTING, PAYMENT_ENVIRONMENT_SETTING, PAYMENT_KEY, SIGNING_SECRET, credentials_for,
)
from app.api.payment_request_security import require_same_origin_payment_request
from app.api.checkout_destination_security import is_approved_checkout_destination
from app.services.account_authorization import (
    AuthorizationResult, CustomerAccountActivity, authorize_customer_activity,
)
from app.services.customer_accounts import CustomerAccountMembership, CustomerAccountRole
from app.services.operating_modes import OperatingMode, determine_operating_mode


router = APIRouter()


@router.api_route("/invitations/onboard", methods=["GET", "HEAD"], response_class=HTMLResponse)
def invitation_onboarding_page():
    """Serve the same instructions for every link. Only explicit activation may redeem it."""
    return HTMLResponse(
        """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Your invitation | UAD 3.6 Validation</title>
<script defer src="/assets/js/invitation-entry.js"></script>
<style>
body { margin: 0; background: #f3f7f6; color: #173738; font: 1.05rem/1.6 system-ui, sans-serif; }
main { max-width: 34rem; margin: 8vh auto; background: white; padding: clamp(1.5rem, 5vw, 3rem);
       border-top: 5px solid #11665b; }
h1 { line-height: 1.15; letter-spacing: -.03em; }
a { display: inline-block; padding: .7rem 1.25rem; background: #11584e; color: white;
    border-radius: .4rem; font-weight: 600; }
a:focus-visible { outline: 3px solid #995000; outline-offset: 4px; }
</style>
</head>
<body>
<main>
<strong>UAD 3.6 Validation</strong>
<h1>Your invitation</h1>
<p>Sign in with an existing identity or create a new one. Use the
<strong>email address that received this invitation</strong> and verify it when prompted.</p>
<p>Keep the activation code in your invitation email private.
Opening this page does not redeem the invitation, create a customer account or issue credits.</p>
<a href="/login">Continue to sign in</a>
</main>
</body>
</html>""",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex, nofollow",
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
                "script-src 'self'; frame-ancestors 'none'; form-action 'none'"
            ),
        },
    )


@router.get("/signed-out", response_class=HTMLResponse)
def signed_out_return_page(request: Request):
    """Public destination; a direct visit never claims to perform sign-out."""
    completed = _valid_logout_notice(request.cookies.get("uad_logout_notice", ""))
    message = (
        "You have been signed out."
        if completed else
        "This is the public return page for UAD sign-out. "
        "Opening this page alone does not confirm that sign-out completed."
    )
    base = request.scope.get("root_path", "").rstrip("/")
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>UAD â€” Sign-out return page</title>
<link rel="stylesheet" href="{base}/assets/css/site.css">
</head>
<body>
<main class="content-section">
<h1>UAD</h1>
<h2>Sign-out return page</h2>
<p>{message}</p>
<nav aria-label="Public navigation">
<p><a href="{base}/login">Sign in</a></p>
<p><a href="{base}/">Home</a></p>
</nav>
</main>
</body>
</html>""",
        headers={"Cache-Control": "no-store"},
    )

class _CallingCodePolicy:
    def recognize_country_calling_code(self, internal_phone_number: str) -> str:
        return "1" if internal_phone_number.startswith("1") else "other"


class _StandardModePolicy:
    def select_operating_mode(self, internal_phone_number: str) -> OperatingMode:
        return OperatingMode.STANDARD


def _verified_identity(request: Request):
    from app import main

    if not request.cookies.get(main.session_cookie_name(session_cookie_path(request))):
        return None
    required = ("WORKOS_API_KEY", "WORKOS_CLIENT_ID", "WORKOS_COOKIE_PASSWORD")
    if any(not credentials_for(request).get(name, "").strip() for name in required):
        raise HTTPException(503, "Hosted sign-in is not configured in the running server.")
    workos = main.WorkOSClient(
        api_key=credentials_for(request)["WORKOS_API_KEY"], client_id=credentials_for(request)["WORKOS_CLIENT_ID"],
    )
    return main._authenticated_workos_user(request, workos)


def require_account_permission(request: Request, *, customer_account_id: str, permission: str) -> str:
    """Return the authenticated local actor after checking the scoped grant."""
    identity = _verified_identity(request)
    headers = {"Cache-Control": "no-store"}
    if not identity or not identity.get("id"):
        raise HTTPException(401, "Sign in to continue.", headers=headers)

    environment = os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "local").strip().lower()
    denied = HTTPException(403, "Permission denied.", headers=headers)
    if (identity.get("email_verified") is not True
            or environment not in {"local", "development", "test", "staging", "production"}
            or not permission.strip() or ":" in permission):
        raise denied

    # Never infer an administrative grant from a persona or customer role.
    with CustomerValidationStore().connection() as db:
        grant = db.execute(
            """SELECT u.user_account_id FROM account_permission_grants g
               JOIN entry_users u ON u.user_account_id=g.user_account_id
               JOIN entry_accounts a ON a.customer_account_id=g.customer_account_id
               WHERE u.workos_user_id=? AND g.customer_account_id=?
                 AND g.permission=? AND g.active=1 AND a.active=1
                 AND (? != 'manage_access' OR EXISTS (
                     SELECT 1 FROM persona_assignments p
                     WHERE p.user_account_id=g.user_account_id AND p.scope=g.customer_account_id
                       AND p.persona_code='access_administrator' AND p.active=1
                 ))""",
            (identity["id"], customer_account_id, f"{environment}:{permission}", permission),
        ).fetchone()
    if grant is None:
        raise denied
    return grant["user_account_id"]


class AccountActionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    customer_account_id: str = Field(min_length=1)
    action: str = Field(min_length=1)
    validation_cycle_id: str | None = Field(default=None, min_length=1)
    case_id: str | None = Field(default=None, min_length=1, pattern=r"^[^:]+$")
    validation_attempt_id: str | None = Field(default=None, min_length=1, pattern=r"^[^:]+$")
    target_user_id: str | None = Field(default=None, min_length=1)
    audit_id: str | None = Field(default=None, min_length=1, pattern=r"^[^:]+$")


_AUDITOR_ACTIONS = frozenset({
    "inspect_access_changes",
    "inspect_transaction_history",
    "inspect_recovery_evidence",
    "compare_sqlite_with_derived_rdf",
    "document_audit_exception",
    "refer_audit_exception",
})


_ACCESS_ADMIN_ACTIONS = frozenset({
    "assign_approved_persona",
    "revoke_approved_persona",
    "grant_approved_permission",
    "revoke_approved_permission",
    "inspect_effective_assignments",
    "investigate_access_discrepancies",
    "record_authorized_access_change",
})


def _can_manage_account_member(identity_id: str, payload: AccountActionCheck) -> bool:
    """Check delegation and the other member's account in the same SQLite snapshot."""
    environment = os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "local").strip().lower()
    if environment not in {"local", "development", "test", "staging", "production"}:
        return False
    with CustomerValidationStore().connection() as db:
        return db.execute(
            """SELECT 1 FROM entry_users u
               JOIN persona_assignments p ON p.user_account_id=u.user_account_id
               JOIN entry_accounts a ON a.customer_account_id=p.scope
               JOIN account_permission_grants g ON g.user_account_id=u.user_account_id
                   AND g.customer_account_id=a.customer_account_id
               JOIN entry_memberships target ON target.customer_account_id=a.customer_account_id
               WHERE u.workos_user_id=? AND u.phone_verified=1
                 AND a.customer_account_id=? AND a.active=1
                 AND p.persona_code='access_administrator' AND p.active=1
                 AND g.permission=? AND g.active=1
                 AND target.user_account_id=? AND target.active=1
                 AND target.user_account_id<>u.user_account_id""",
            (identity_id, payload.customer_account_id, f"{environment}:manage_access", payload.target_user_id),
        ).fetchone() is not None


_VALIDATION_RECOVERY_ACTIONS = frozenset({
    "inspect_overdue_attempt",
    "check_worker_activity",
    "recover_committed_result",
    "recover_confirmed_abandonment",
    "refer_payment_discrepancy",
})


def _can_access_recovery_attempt(identity_id: str, payload: AccountActionCheck) -> bool:
    """Authorize an assigned attempt. IT-96 checks recovery eligibility at execution."""
    environment = os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "local").strip().lower()
    if environment not in {"local", "development", "test", "staging", "production"}:
        return False
    permission = f"{environment}:attempt:{payload.validation_attempt_id}:validation_recovery"
    with CustomerValidationStore().connection() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cv_attempts'"
        ).fetchone():
            return False
        return db.execute(
            """SELECT 1 FROM entry_users u
               JOIN persona_assignments p ON p.user_account_id=u.user_account_id
               JOIN entry_accounts a ON a.customer_account_id=p.scope
               JOIN account_permission_grants g ON g.user_account_id=u.user_account_id
                   AND g.customer_account_id=a.customer_account_id
               JOIN account_validation_cycles c ON c.customer_account_id=a.customer_account_id
               JOIN cv_attempts t ON t.cycle_id=c.validation_cycle_id
               WHERE u.workos_user_id=? AND u.phone_verified=1
                 AND a.customer_account_id=? AND a.active=1
                 AND p.persona_code='validation_operator' AND p.active=1
                 AND t.attempt_id=? AND g.permission=? AND g.active=1""",
            (identity_id, payload.customer_account_id, payload.validation_attempt_id, permission),
        ).fetchone() is not None


# Execution still checks refund eligibility, credit holds and provider evidence.
_FINANCIAL_CASE_GRANTS = {
    "reconcile_purchase": "financial_reconciliation",
    "reconcile_credit_entry": "financial_reconciliation",
    "inspect_provider_transaction": "financial_reconciliation",
    "approve_eligible_refund": "refund_approval",
    "initiate_eligible_refund_with_hold": "refund_approval",
    "investigate_uncertain_provider_response": "provider_recovery",
    "apply_verified_refund_result_once": "provider_recovery",
    "review_financial_recovery_exception": "provider_recovery",
}

_SUPPORT_CASE_ACTIONS = frozenset({
    "check_account_status",
    "read_onboarding_requirements",
    "check_verification_status",
    "check_transaction_status",
    "check_validation_status",
    "refer_billing_discrepancy",
    "refer_interrupted_cycle",
})

_CURRENT_REVIEW_ACTIONS = {"read_report", "inspect_findings"}
_HISTORY_REVIEW_ACTIONS = {"compare_cycle_results", "identify_validation_history_issues"}


def _can_review_cycle(identity_id: str, payload: AccountActionCheck) -> bool:
    """Check the current assignment and coverage of any requested history together."""
    with CustomerValidationStore().connection() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cv_result_reviewers'"
        ).fetchone():
            return False
        coverage = db.execute(
            """SELECT count(*), count(rr.result_id)
               FROM entry_users u
               JOIN entry_memberships m ON m.user_account_id=u.user_account_id
               JOIN entry_accounts a ON a.customer_account_id=m.customer_account_id
               JOIN persona_assignments p ON p.user_account_id=u.user_account_id AND p.scope=a.customer_account_id
               JOIN account_validation_cycles v ON v.customer_account_id=a.customer_account_id
               JOIN cv_cycles c ON c.cycle_id=v.validation_cycle_id
               JOIN cv_results r ON r.cycle_id=c.cycle_id
               LEFT JOIN cv_result_reviewers rr ON rr.result_id=r.result_id AND rr.user_account_id=u.user_account_id
               WHERE u.workos_user_id=? AND u.phone_verified=1
                 AND a.customer_account_id=? AND a.active=1 AND c.cycle_id=?
                 AND p.persona_code='appraisal_reviewer' AND p.active=1
                 AND m.role=? AND m.active=1
               HAVING max(rr.result_id=json_extract(c.document, '$.current_validation_result_id'))=1""",
            (identity_id, payload.customer_account_id, payload.validation_cycle_id, CustomerAccountRole.REVIEWER.value),
        ).fetchone()
    if coverage is None:
        return False
    total, assigned = coverage
    return payload.action in _CURRENT_REVIEW_ACTIONS or total == assigned


_DEVELOPER_ACTIONS = frozenset({
    "run_development_tests",
    "debug_reproduced_defect",
    "read_redacted_diagnostics",
    "simulate_payment_failure",
    "simulate_validation_failure",
})

_QA_ACTIONS = frozenset({
    "run_acceptance_tests",
    "run_regression_tests",
    "test_role_boundaries_with_fixtures",
    "test_sponsored_billing_with_fixtures",
    "record_defect",
    "verify_fix",
})

_ORGANIZATION_PERMISSIONS = {
    "add_verified_appraiser": "manage_roster",
    "end_membership_preserving_history": "manage_roster",
    "sponsor_order": "manage_sponsorship",
}
_AMC = "amc_administrator"
_LENDER = "lender_administrator"
_BILLING = "billing_administrator"
_BILLING_ROLE = CustomerAccountRole.BILLING_ADMINISTRATOR.value

# Each action requires both an eligible persona and the independent account role.
_ORGANIZATION_ROLES = {
    "inspect_assigned_validation_history": (CustomerAccountRole.REVIEWER.value, (_LENDER,)),
    "view_transactions": (_BILLING_ROLE, (_LENDER,)),
    "review_assigned_result": (CustomerAccountRole.REVIEWER.value, (_AMC,)),
    "purchase_credits": (_BILLING_ROLE, (_AMC, _LENDER, _BILLING)),
    "read_invoice": (_BILLING_ROLE, (_AMC, _BILLING)),
    "read_credit_balance": (_BILLING_ROLE, (_BILLING,)),
    "inspect_credit_ledger": (_BILLING_ROLE, (_BILLING,)),
    "inspect_purchases": (_BILLING_ROLE, (_BILLING,)),
    "check_payments": (_BILLING_ROLE, (_BILLING,)),
    "check_refund_status": (_BILLING_ROLE, (_BILLING,)),
    "trace_charge": (_BILLING_ROLE, (_BILLING,)),
}


@router.post("/account/permissions/check")
def check_account_action(request: Request, payload: AccountActionCheck):
    """Check the requested action and scope. Execution must still authorize the specific resource."""
    require_same_origin_payment_request(request)
    headers = {"Cache-Control": "no-store"}
    identity = _verified_identity(request)
    if not identity or not identity.get("id"):
        raise HTTPException(401, "Sign in to continue.", headers=headers)
    denied = HTTPException(403, "Permission denied.", headers=headers)
    if identity.get("email_verified") is not True:
        raise denied
    scopes = (payload.audit_id, payload.target_user_id, payload.case_id,
              payload.validation_cycle_id, payload.validation_attempt_id)
    if sum(scope is not None for scope in scopes) > 1:
        raise denied
    if payload.target_user_id is not None:
        if payload.action not in _ACCESS_ADMIN_ACTIONS:
            raise denied
        if not _can_manage_account_member(identity["id"], payload):
            raise denied
        return JSONResponse(content={"allowed": True}, headers=headers)
    if payload.validation_attempt_id is not None:
        if payload.action not in _VALIDATION_RECOVERY_ACTIONS:
            raise denied
        if not _can_access_recovery_attempt(identity["id"], payload):
            raise denied
        return JSONResponse(content={"allowed": True}, headers=headers)
    if payload.validation_cycle_id is not None:
        if payload.action not in _CURRENT_REVIEW_ACTIONS | _HISTORY_REVIEW_ACTIONS:
            raise denied
        if not _can_review_cycle(identity["id"], payload):
            raise denied
        return JSONResponse(content={"allowed": True}, headers=headers)

    permission = _ORGANIZATION_PERMISSIONS.get(payload.action)
    if payload.audit_id is not None or payload.case_id is not None:
        environment = os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "local").strip().lower()
        if environment not in {"local", "development", "test", "staging", "production"}:
            raise denied
        if payload.audit_id is not None:
            if payload.action not in _AUDITOR_ACTIONS:
                raise denied
            permission = f"{environment}:audit:{payload.audit_id}:read_evidence"
            role, personas = None, ("auditor",)
        elif payload.action in _SUPPORT_CASE_ACTIONS:
            grant, persona = payload.action, "customer_support"
        elif payload.action in _FINANCIAL_CASE_GRANTS:
            grant, persona = _FINANCIAL_CASE_GRANTS[payload.action], "financial_operator"
        else:
            raise denied
        if payload.case_id is not None:
            permission = f"{environment}:case:{payload.case_id}:{grant}"
            role, personas = None, (persona,)
    elif permission:
        role, personas = None, (_AMC, _LENDER)
    elif payload.action in _DEVELOPER_ACTIONS:
        # Only the server selects the environment. Customer roles cannot substitute for a grant.
        if os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower() != "development":
            raise denied
        permission = f"development:{payload.action}"
        role, personas = None, ("developer",)
    elif payload.action in _QA_ACTIONS:
        environment = os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower()
        if environment not in {"test", "staging"}:
            raise denied
        permission = f"{environment}:{payload.action}"
        role, personas = None, ("qa_staff",)
    elif payload.action in _ORGANIZATION_ROLES:
        role, personas = _ORGANIZATION_ROLES[payload.action]
    else:
        raise denied

    if not _has_scoped_access(identity["id"], payload.customer_account_id, personas, permission, role):
        raise denied
    return JSONResponse(content={"allowed": True}, headers=headers)


def _has_scoped_access(identity_id, scope, personas, permission, role=None) -> bool:
    # Read the assignment and its independent grant in one SQLite snapshot.
    with CustomerValidationStore().connection() as db:
        allowed = db.execute(
            """SELECT 1 FROM entry_users u
               JOIN persona_assignments p ON p.user_account_id=u.user_account_id
               JOIN entry_accounts a ON a.customer_account_id=p.scope
               WHERE u.workos_user_id=? AND u.phone_verified=1
                 AND a.customer_account_id=? AND a.active=1
                 AND p.active=1 AND p.persona_code IN (SELECT value FROM json_each(?))
                 AND (EXISTS (
                     SELECT 1 FROM account_permission_grants g
                     WHERE g.user_account_id=u.user_account_id AND g.customer_account_id=a.customer_account_id
                       AND g.permission=? AND g.active=1
                 ) OR EXISTS (
                     SELECT 1 FROM entry_memberships m
                     WHERE m.user_account_id=u.user_account_id AND m.customer_account_id=a.customer_account_id
                       AND m.role=? AND m.active=1
                 ))""",
            (identity_id, scope, json.dumps(personas), permission, role),
        ).fetchone()
    return allowed is not None


def _require_qa_workspace(request: Request) -> None:
    headers = {"Cache-Control": "no-store"}
    if os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower() != "qa":
        raise HTTPException(403, "Permission denied.", headers=headers)
    identity = _verified_identity(request)
    if not identity or not identity.get("id"):
        raise HTTPException(401, "Sign in to continue.", headers=headers)
    if identity.get("email_verified") is not True or not _has_scoped_access(
        identity["id"], "prepared-qa-fixtures", ("qa_staff", "developer"), "qa:access_workspace"
    ):
        raise HTTPException(403, "Permission denied.", headers=headers)


@router.get("/workspace", response_class=HTMLResponse)
def qa_workspace(request: Request):
    _require_qa_workspace(request)
    return HTMLResponse(
        """<!doctype html><html lang="en"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>QA workspace | UAD</title></head><body>
        <main><h1>QA workspace</h1><p>Use only the approved test data.</p></main>
        </body></html>""",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/workspace")
def qa_workspace_context(request: Request):
    _require_qa_workspace(request)
    return JSONResponse({"environment": "qa"}, headers={"Cache-Control": "no-store"})


class AccountPermissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    customer_account_id: str = Field(min_length=1)
    target_user_id: str = Field(min_length=1)
    permission: str = Field(min_length=1)


@router.post("/account/permissions")
def request_account_permission(request: Request, payload: AccountPermissionRequest):
    require_same_origin_payment_request(request)
    actor_id = require_account_permission(
        request, customer_account_id=payload.customer_account_id, permission="manage_access",
    )
    if payload.target_user_id == actor_id:
        # Commit the audit before raising HTTPException so the denial survives rollback.
        with CustomerValidationStore().connection() as db:
            db.execute(
                """INSERT INTO entry_audit (event_type, customer_account_id, actor_id)
                   VALUES ('self_escalation_denied', ?, ?)""",
                (payload.customer_account_id, actor_id),
            )
    # Managing access alone does not authorize delegating arbitrary permissions.
    raise HTTPException(403, "Permission denied.", headers={"Cache-Control": "no-store"})


class AccountClosureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    customer_account_id: str = Field(min_length=1)


@router.post("/account/close")
def check_account_closure(request: Request, payload: AccountClosureRequest):
    context = _account_context(request)
    headers = {"Cache-Control": "no-store"}
    account_id = payload.customer_account_id
    # Only active memberships in the requested account count. A roster link
    # and ownership of the appraiser's own account confer no client authority.
    if not any(
        account["customer_account_id"] == account_id
        and CustomerAccountRole.OWNER.value in account["roles"]
        for account in context["accounts"]
    ):
        raise HTTPException(403, "Account closure is not permitted.", headers=headers)
    # An account ID alone cannot satisfy the lifecycle service's prerequisites.
    raise HTTPException(
        409, "Closure requires explicit owner confirmation and an outstanding obligations check.",
        headers=headers,
    )


class AccountInvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    customer_account_id: str = Field(min_length=1)
    recipient_email: str = Field(min_length=1, max_length=254)


@router.post("/account/invitations")
def invite_account_member(request: Request, payload: AccountInvitationRequest):
    identity = _verified_identity(request)
    if not identity or not identity.get("id"):
        raise HTTPException(401, "Sign in to invite a member.")
    if identity.get("email_verified") is not True:
        raise HTTPException(403, "Verify your sign-in email first.")
    if (request.headers.getlist("origin") != [str(request.base_url).rstrip("/")]
            or request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"])):
        raise HTTPException(403, "Invitations require a same-origin request.")

    try:
        invitation_id, created = CustomerValidationStore().invite_account_member(
            identity_id=identity["id"], owner_email=identity.get("email") or "",
            account_id=payload.customer_account_id, recipient_email=payload.recipient_email,
        )
    except PermissionError:
        raise HTTPException(403, "You cannot invite members to this account.") from None
    except ValueError:
        raise HTTPException(422, "Provide a valid email address for another person.") from None
    return JSONResponse(
        {"invitation_id": invitation_id, "status": "pending"},
        status_code=201 if created else 200, headers={"Cache-Control": "no-store"},
    )


class RosterAddition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    client_account_id: str = Field(min_length=1)
    license_number: str = Field(min_length=1)
    issuing_state: str = Field(pattern="^[A-Za-z]{2}$")


@router.get("/account/reports")
def get_client_reports(request: Request, client_account_id: str):
    """List client-scoped validation metadata without exposing appraiser-owned files."""
    headers = {"Cache-Control": "private, no-store"}
    identity = _verified_identity(request)
    if not identity:
        raise HTTPException(401, "Sign in to list reports.", headers=headers)
    if identity.get("email_verified") is not True:
        raise HTTPException(403, "Verify your sign-in email first.", headers=headers)
    if not client_account_id.strip() or len(request.query_params.getlist("client_account_id")) != 1:
        raise HTTPException(400, "Specify one client account.", headers=headers)

    def may_list(user_id, role):
        try:
            role = CustomerAccountRole(role)
        except ValueError:
            return False
        membership = CustomerAccountMembership(
            human_user_id=user_id, role=role, active=True, customer_account_id=client_account_id,
        )
        return any(
            authorize_customer_activity(membership, client_account_id, activity).result
            is AuthorizationResult.ALLOWED
            for activity in (
                CustomerAccountActivity.VIEW_REPORTS_FINDINGS_AND_CYCLE_HISTORIES,
                CustomerAccountActivity.SUBMIT_REPORTS_AND_MANAGE_VALIDATION_CYCLES,
            )
        )

    try:
        reports = CustomerValidationStore().client_reports(
            identity_id=str(identity["id"]), client_account_id=client_account_id, may_list=may_list,
        )
    except PermissionError:
        raise HTTPException(403, "You cannot list reports for this account.", headers=headers) from None
    return JSONResponse(content={"reports": reports}, headers=headers)


@router.get("/account/roster")
def get_client_roster(request: Request, client_account_id: str):
    """Return only the active roster of the requested company."""
    headers = {"Cache-Control": "private, no-store"}
    identity = _verified_identity(request)
    if not identity:
        raise HTTPException(401, "Sign in to view the roster.", headers=headers)
    if identity.get("email_verified") is not True:
        raise HTTPException(403, "Verify your sign-in email first.", headers=headers)
    if not client_account_id.strip() or len(request.query_params.getlist("client_account_id")) != 1:
        raise HTTPException(400, "Specify one client account.", headers=headers)
    try:
        rows = CustomerValidationStore().active_roster_for_viewer(
            identity_id=str(identity["id"]), client_account_id=client_account_id,
        )
    except PermissionError:
        raise HTTPException(403, "You cannot view this roster.", headers=headers) from None
    return JSONResponse(content={"memberships": rows}, headers=headers)


def _roster_change_identity(request: Request) -> str:
    identity = _verified_identity(request)
    if not identity:
        raise HTTPException(401, "Sign in to manage the roster.")
    if identity.get("email_verified") is not True:
        raise HTTPException(403, "Verify your sign-in email first.")
    if (request.headers.getlist("origin") != [str(request.base_url).rstrip("/")]
            or request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"])):
        raise HTTPException(403, "Roster changes require a same-origin request.")
    return str(identity["id"])


class RosterEnd(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    client_account_id: str = Field(min_length=1)


@router.post("/account/roster/{membership_id}/end")
def end_roster_membership(request: Request, membership_id: str, payload: RosterEnd):
    actor = _roster_change_identity(request)
    try:
        CustomerValidationStore().end_roster_membership(
            identity_id=actor, client_account_id=payload.client_account_id,
            membership_id=membership_id,
        )
    except PermissionError:
        raise HTTPException(403, "You cannot manage this roster.") from None
    except LookupError:
        raise HTTPException(404, "Roster membership unavailable.") from None
    except ValueError:
        raise HTTPException(409, "Cannot end the membership before it starts.") from None
    return JSONResponse(
        content={"roster_membership_id": membership_id, "status": "ended"},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/account/roster", status_code=201)
def add_verified_appraiser(request: Request, payload: RosterAddition):
    actor = _roster_change_identity(request)
    try:
        membership_id, created = CustomerValidationStore().add_roster_member(
            identity_id=actor, client_account_id=payload.client_account_id,
            license_number=payload.license_number, issuing_state=payload.issuing_state.upper(),
        )
    except PermissionError:
        raise HTTPException(403, "You cannot manage this roster.") from None
    except LookupError:
        raise HTTPException(404, "No eligible verified appraiser was found.") from None
    return JSONResponse(
        status_code=201 if created else 200,
        content={"roster_membership_id": membership_id},
        headers={"Cache-Control": "no-store"},
    )


class InvitationActivationForm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    invitation_id: str = Field(min_length=1, max_length=64)
    activation_code: SecretStr = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=200)
    phone_number: str = Field(pattern=r"^[0-9]{1,15}$")
    account_display_name: str = Field(min_length=1, max_length=200)
    primary_contact_name: str = Field(min_length=1, max_length=200)
    primary_contact_email: str = Field(min_length=1, max_length=320)


@router.post("/invitations/activate")
def activate_invitation(request: Request, payload: dict):
    """Accept only explicit same-origin submission under the verified session."""
    if (request.headers.get("origin") != str(request.base_url).rstrip("/")
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"):
        raise HTTPException(403, "Use the UAD invitation page.")
    user = _verified_identity(request)
    if not user:
        raise HTTPException(401, "Sign in again using your invitation link.")
    email = user.get("email")
    if user.get("email_verified") is not True or not isinstance(email, str) or not email.strip():
        raise HTTPException(403, "Verify your sign-in email before activating the invitation.")
    try:
        form = InvitationActivationForm.model_validate(payload)
        data = invitations.InvitationOnboardingData(
            display_name=form.display_name, phone_number=form.phone_number,
            account_type="solo",
            account_information={
                "display_name": form.account_display_name,
                "primary_contact_name": form.primary_contact_name,
                "primary_contact_email": form.primary_contact_email,
            },
        )
        result = invitations.activate_customer_invitation(
            CustomerValidationStore(),
            activation_code=form.activation_code.get_secret_value().strip(),
            expected_invitation_id=form.invitation_id,
            identity=invitations.SignedInIdentity(str(user["id"]), email.strip(), True),
            now=datetime.now(timezone.utc), onboarding_data=data,
        )
    except invitations.CustomerInvitationActivationDenied as exc:
        if exc.retry_after_seconds is not None:
            raise HTTPException(429, "Too many attempts. Please try again later.",
                                headers={"Retry-After": str(exc.retry_after_seconds)}) from None
        raise HTTPException(403, "Check your invitation, code and sign-in email.") from None
    except ValueError:
        # Never echo submitted values or validation diagnostics containing the code.
        raise HTTPException(422, "Check your invitation and contact details.") from None
    return JSONResponse(
        {"user_account_id": result.user_account_id,
         "customer_account_id": result.customer_account_id, "landing_url": "/"},
        headers={"Cache-Control": "no-store"},
    )


def _account_context(request: Request, *, landing_only: bool = False) -> dict:
    identity = _verified_identity(request)
    if identity is None:
        raise HTTPException(401, "Sign in to use customer-account validation.")
    store = CustomerValidationStore()
    user = store.user_for_identity(str(identity["id"]))
    if user is None:
        headers = {"Cache-Control": "no-store"}
        if (landing_only and identity.get("email_verified") is True
                and isinstance(identity.get("email"), str) and identity["email"].strip()):
            headers["X-UAD-Account-Setup"] = "required"
        raise HTTPException(
            403, "The authenticated identity has no registered customer user link.",
            headers=headers,
        )
    return linked_account_context(store, user, landing_only=landing_only)


def linked_account_context(store: CustomerValidationStore, user: dict, *, landing_only: bool = False) -> dict:
    """Evaluate current permissions for an already resolved customer identity."""
    if not user["phone_verified"]:
        if not landing_only:
            raise HTTPException(403, "A verified phone number is required for account validation.")
        # Do not infer an operating mode from an unverified number.
        return {
            "user_account_id": user["user_account_id"],
            "display_name": user["display_name"],
            "phone_verification_required": True,
            "operating_mode": None,
            "accounts": [
                {**account, "can_validate": False}
                for account in store.accounts_for_user(user["user_account_id"])
            ],
        }
    mode = determine_operating_mode(
        user["internal_phone_number"], _CallingCodePolicy(), _StandardModePolicy(),
    )
    accounts = store.accounts_for_user(user["user_account_id"])
    for account in accounts:
        account["can_validate"] = not mode.demo_limitations_apply and any(
            authorize_customer_activity(
                CustomerAccountMembership(
                    human_user_id=user["user_account_id"],
                    role=CustomerAccountRole(role), active=True,
                    customer_account_id=account["customer_account_id"],
                ),
                account["customer_account_id"],
                CustomerAccountActivity.SUBMIT_REPORTS_AND_MANAGE_VALIDATION_CYCLES,
            ).result is AuthorizationResult.ALLOWED
            for role in account["roles"]
        )
    return {
        "user_account_id": user["user_account_id"],
        "display_name": user["display_name"],
        "operating_mode": mode.mode.value,
        "accounts": accounts,
    }


def _selected_account(context: dict, customer_account_id: str) -> dict:
    for account in context["accounts"]:
        if account["customer_account_id"] == customer_account_id and account["can_validate"]:
            return account
    raise HTTPException(403, "An active validation membership in this customer account is required.")


_APPRAISER_JURISDICTIONS = (
    ("AL", "Alabama"),
    ("AK", "Alaska"),
    ("AS", "American Samoa"),
    ("AZ", "Arizona"),
    ("AR", "Arkansas"),
    ("CA", "California"),
    ("CO", "Colorado"),
    ("CT", "Connecticut"),
    ("DE", "Delaware"),
    ("DC", "District of Columbia"),
    ("FL", "Florida"),
    ("GA", "Georgia"),
    ("GU", "Guam"),
    ("HI", "Hawaii"),
    ("ID", "Idaho"),
    ("IL", "Illinois"),
    ("IN", "Indiana"),
    ("IA", "Iowa"),
    ("KS", "Kansas"),
    ("KY", "Kentucky"),
    ("LA", "Louisiana"),
    ("ME", "Maine"),
    ("MD", "Maryland"),
    ("MA", "Massachusetts"),
    ("MI", "Michigan"),
    ("MN", "Minnesota"),
    ("MS", "Mississippi"),
    ("MO", "Missouri"),
    ("MT", "Montana"),
    ("NE", "Nebraska"),
    ("NV", "Nevada"),
    ("NH", "New Hampshire"),
    ("NJ", "New Jersey"),
    ("NM", "New Mexico"),
    ("NY", "New York"),
    ("NC", "North Carolina"),
    ("ND", "North Dakota"),
    ("MP", "Northern Mariana Islands"),
    ("OH", "Ohio"),
    ("OK", "Oklahoma"),
    ("OR", "Oregon"),
    ("PA", "Pennsylvania"),
    ("PR", "Puerto Rico"),
    ("RI", "Rhode Island"),
    ("SC", "South Carolina"),
    ("SD", "South Dakota"),
    ("TN", "Tennessee"),
    ("TX", "Texas"),
    ("VI", "U.S. Virgin Islands"),
    ("UT", "Utah"),
    ("VT", "Vermont"),
    ("VA", "Virginia"),
    ("WA", "Washington"),
    ("WV", "West Virginia"),
    ("WI", "Wisconsin"),
    ("WY", "Wyoming"),
)


_REGISTRATION_COOKIE = "__Host-uad-registration"
_REGISTRATION_TTL = 600
_REGISTRATION_PATH = "/account/appraiser-registration"


def _registration_sign_in(request: Request, account_id: str):
    from workos.session import seal_data

    if not account_id.strip() or len(account_id) > 256:
        raise HTTPException(400, "Invalid account selection.")
    state = secrets.token_urlsafe(32)
    response = _hosted_sign_in(request, state=state)
    cookie = seal_data(
        {"purpose": "appraiser-registration", "account": account_id,
         "state": state, "issued": int(time.time())},
        credentials_for(request)["WORKOS_COOKIE_PASSWORD"],
    )
    response.set_cookie(
        _REGISTRATION_COOKIE, cookie, max_age=_REGISTRATION_TTL,
        secure=True, httponly=True, samesite="lax", path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def registration_return(request: Request, cookie_password: str) -> str:
    """Validate the browser-bound continuation before exchanging the code."""
    from workos.session import unseal_data

    states = request.query_params.getlist("state")
    cookie = request.cookies.get(_REGISTRATION_COOKIE)
    base = request.scope.get("root_path", "").rstrip("/")
    if base in ("/uad", "/uad-qa") and cookie is None:
        return _consume_login(request, base)
    if cookie is None and not states:
        return "/"
    invalid = HTTPException(400, "Sign-in could not be confirmed. Please start again.")
    if not cookie or len(states) != 1 or not states[0].isascii():
        raise invalid
    try:
        saved = unseal_data(cookie, cookie_password)
    except Exception:
        raise invalid from None
    if (not isinstance(saved, dict)
            or saved.get("purpose") != "appraiser-registration"
            or not isinstance(saved.get("state"), str)
            or not secrets.compare_digest(saved["state"], states[0])
            or not isinstance(saved.get("issued"), int)
            or not 0 <= int(time.time()) - saved["issued"] < _REGISTRATION_TTL
            or not isinstance(saved.get("account"), str) or not saved["account"]):
        raise invalid
    # Only this local page is permitted. The page checks current ownership.
    return _REGISTRATION_PATH + "?" + urlencode({"customer_account_id": saved["account"]})


def clear_registration_return(response: RedirectResponse) -> None:
    response.delete_cookie(_REGISTRATION_COOKIE, path="/", secure=True,
                           httponly=True, samesite="lax")


@router.get(_REGISTRATION_PATH, response_class=HTMLResponse)
def appraiser_registration_page(request: Request, customer_account_id: str):
    """IT-86R1S1. Viewing registration neither looks up nor records a license."""
    try:
        context = _account_context(request, landing_only=True)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        return _registration_sign_in(request, customer_account_id)
    return _registration_form(context, customer_account_id, request=request)


def _registration_context(identity_id):
    store = CustomerValidationStore()
    user = store.user_for_identity(identity_id)
    if user is None:
        raise HTTPException(403, "A registered account is required.")
    return {**linked_account_context(store, user, landing_only=True), "identity_id": identity_id}


def _registration_support_contact(request):
    """Accept a public support mailbox from server configuration only."""
    import re

    address = getattr(request.app.state, "registration_support_email", None)
    if address is None:
        address = os.getenv("UAD_REGISTRATION_SUPPORT_EMAIL", "")
    if (isinstance(address, str) and len(address) <= 254
            and re.fullmatch(r"[A-Za-z0-9_+.-]+@[A-Za-z0-9-]+(?:[.][A-Za-z0-9-]+)+", address)):
        return f'<a href="mailto:{escape(address)}">{escape(address)}</a>'
    return "the UAD support contact provided by your account administrator"


def _registration_review(request, context, account_id, *, number=None, state=None,
                         confirmation=None):
    from hashlib import sha256
    from workos.session import seal_data, unseal_data
    from app import main

    owner = {"identity_id": context["identity_id"], "account_id": account_id,
             "user_id": context["user_account_id"], "name": context["display_name"]}
    session = request.cookies.get(main.session_cookie_name(session_cookie_path(request)))
    if not session:
        raise HTTPException(401, "Sign in to register.")
    binding = sha256(session.encode()).hexdigest()
    key = credentials_for(request)["WORKOS_COOKIE_PASSWORD"]
    store = CustomerValidationStore()
    registry = getattr(request.app.state, "asc_registry", None)
    status_code = 200
    action = escape(_REGISTRATION_PATH + "?" + urlencode({"customer_account_id": account_id}))
    try:
        if confirmation is None:
            review = invitations.review_appraiser_registration(
                store, owner=owner, registry=registry, number=number, state=state,
            )
            token = seal_data({
                "purpose": "confirm-appraiser-license", "issued": int(time.time()),
                "owner": owner, "session": binding, "review": review,
            }, key)
            content = f"""
<h2>Review your ASC registry match</h2>
<p>Confirm that this active license belongs to you.</p>
<dl>
<dt>Appraiser</dt><dd>{escape(review["registry_name"])}</dd>
<dt>License number</dt><dd>{escape(number)}</dd>
<dt>Issuing state or jurisdiction</dt><dd>{escape(state)}</dd>
<dt>Status</dt><dd>Active</dd>
</dl>
<form method="post" action="{action}">
<input type="hidden" name="confirmation" value="{escape(token, quote=True)}">
<button type="submit">Confirm registration</button>
</form>
<p><a href="{action}">This is not my license. Enter different details.</a></p>"""
        else:
            try:
                saved = unseal_data(confirmation, key)
            except Exception:
                raise HTTPException(400, "Invalid confirmation. Look up the license again.") from None
            if (not isinstance(saved, dict)
                    or saved.get("purpose") != "confirm-appraiser-license"
                    or saved.get("owner") != owner
                    or saved.get("session") != binding
                    or type(saved.get("issued")) is not int
                    or not 0 <= int(time.time()) - saved["issued"] < _REGISTRATION_TTL):
                raise HTTPException(403, "Confirmation unavailable. Look up the license again.")
            invitations.confirm_appraiser_registration(
                store, owner=owner, registry=registry, review=saved["review"],
                now=datetime.now(timezone.utc),
                offer=getattr(request.app.state, "introductory_offer", None),
            )
            content = '<p role="status">Registration is complete. Your license is verified.</p>'
    except invitations.RegistrationLicenseConflict:
        status_code = 409
        content = f"""
<p role="alert">This license cannot be registered to this account.</p>
<p>Check your license number and issuing state. If both are correct,
contact {_registration_support_contact(request)} for help.</p>
<p><a href="{action}">Return to license entry</a></p>"""
    except invitations.CustomerInvitationActivationDenied:
        raise HTTPException(403, "Registration cannot be completed for this account.") from None
    except invitations.InvalidLicense:
        # Show only the customer's own input. Never return the rejected ASC
        # record, the reason for refusal, or a previous confirmation token.
        return _registration_form(
            context, account_id, number=number or "", state=state or "",
            registry_mismatch=True,
        )
    except invitations.RegistryUnavailable:
        return _registration_form(context, account_id, registry_unavailable=True)
    except invitations.InvalidIntroductoryOffer:
        raise HTTPException(503, "Introductory offer terms are unavailable.") from None

    return _registration_result(content, status_code)


def _registration_result(content: str, status_code: int) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Appraiser registration | UAD 3.6</title>
<style>
body {{ margin:0; background:#f4f7fa; color:#183144; font:1rem/1.5 system-ui,sans-serif }}
main {{ max-width:32rem; margin:6vh auto; padding:2rem; background:white;
        border-top:4px solid #11695e; overflow-wrap:anywhere }}
h1 {{ font-size:1.65rem }} h2 {{ font-size:1.25rem }}
dt {{ font-weight:600 }} dd {{ margin:0 0 1rem }}
button {{ padding:.75rem 1.2rem; background:#11695e; color:white;
          font:inherit; border:0; border-radius:.3rem; cursor:pointer }}
</style></head><body><main><strong>UAD 3.6</strong>
<h1>Appraiser registration</h1>{content}</main></body></html>""",
        status_code=status_code,
        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "same-origin",
                 "Content-Security-Policy": "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"},
    )


@router.post(_REGISTRATION_PATH, response_class=HTMLResponse)
async def check_registration_details(request: Request, customer_account_id: str):
    """Validate the entry before lookup. Only an explicit confirmation can verify."""
    from urllib.parse import parse_qs
    from starlette.concurrency import run_in_threadpool

    if (request.headers.getlist("origin") != [str(request.base_url).rstrip("/")]
            or request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"])):
        raise HTTPException(403, "Registration requires a same-origin request.")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != (
        "application/x-www-form-urlencoded"
    ):
        raise HTTPException(415, "Submit the registration form.")
    if len(request.query_params.getlist("customer_account_id")) != 1:
        raise HTTPException(400, "Select one account.")
    identity = await run_in_threadpool(_verified_identity, request)
    if not identity:
        raise HTTPException(401, "Sign in to register.")
    if identity.get("email_verified") is not True:
        raise HTTPException(403, "Verify your sign-in email first.")
    context = await run_in_threadpool(_registration_context, str(identity["id"]))

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, "Registration details are too long.")
        body.extend(chunk)
    try:
        form = parse_qs(body.decode("ascii"), keep_blank_values=True,
                        max_num_fields=2, strict_parsing=True, errors="strict")
    except ValueError:
        raise HTTPException(400, "Invalid registration form.") from None
    if set(form) == {"confirmation"} and len(form["confirmation"]) == 1:
        return await run_in_threadpool(
            _registration_review, request, context, customer_account_id,
            confirmation=form["confirmation"][0],
        )
    if any(key not in {"license_number", "issuing_state"} or len(values) != 1
           for key, values in form.items()):
        raise HTTPException(400, "Submit one license number and one issuing state.")
    number = form.get("license_number", [""])[0]
    state = form.get("issuing_state", [""])[0]
    return await run_in_threadpool(
        _registration_form, context, customer_account_id,
        number=number, state=state, submitted=True, request=request,
    )


def _registration_form(context: dict, customer_account_id: str, *,
                       number: str = "", state: str = "", submitted: bool = False,
                       request: Request | None = None,
                       registry_mismatch: bool = False,
                       registry_unavailable: bool = False):
    if not any(
        account["customer_account_id"] == customer_account_id and "owner" in account["roles"]
        for account in context["accounts"]
    ):
        raise HTTPException(403, "An active account owner is required.")

    store = CustomerValidationStore()
    # Resolve account type from durable onboarding evidence, never from the URL.
    with store.connection() as db:
        solo = any(
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone() and db.execute(
                f"SELECT 1 FROM {table} WHERE customer_account_id=? "
                "AND user_account_id=? AND account_type='solo'",
                (customer_account_id, context["user_account_id"]),
            ).fetchone()
            for table in ("customer_signup_accounts", "customer_invitation_activations",
                          "customer_signup_grants")
        )
    if not solo:
        raise HTTPException(403, "A personal appraiser account is required.")
    verification = store.appraiser_verification_for_account(customer_account_id)
    if verification and verification["verified"]:
        # IT-86R4S1. Only the owner's GET may display the saved registration.
        if request is None or request.method != "GET" or submitted:
            raise HTTPException(409, "This appraiser account is already verified.")
        return _registration_result(
            "<h2>Verified registration</h2><dl>"
            f"<dt>License number</dt><dd>{escape(verification['license_number'])}</dd>"
            f"<dt>Issuing state</dt><dd>{escape(verification['issuing_state'])}</dd>"
            f"<dt>Verification date</dt><dd>{escape(verification['verification_date'])}</dd>"
            "</dl>",
            200,
        )

    retry = None
    if not submitted and not registry_mismatch:
        retry = invitations.pending_registration_details(
            store, customer_account_id, context["user_account_id"],
        )
        if retry:
            number, state = retry
        elif registry_unavailable:
            raise HTTPException(409, "Registration changed. Reopen the registration page.")

    errors = {}
    if registry_mismatch:
        errors["registry"] = (
            "We could not verify your license. Check your license number and issuing "
            "state, then try again. If your account name needs correction, contact support."
        )
    elif submitted:
        if not number.strip():
            errors["license"] = "Enter your license number."
        elif (not number.isascii() or not any(c.isalnum() for c in number)
              or any(not c.isalnum() and c not in ".-" for c in number)):
            errors["license"] = (
                "Use only letters Aâ€“Z, digits, periods and hyphens in your license number."
            )
        if state not in dict(_APPRAISER_JURISDICTIONS):
            errors["state"] = "Choose the issuing state or jurisdiction."
            state = ""

    def field_error(key):
        if key not in errors:
            return ""
        return f'<p id="{key}-error" role="alert">{escape(errors[key])}</p>'

    def error_attributes(key):
        if key not in errors:
            return ""
        return f'aria-invalid="true" aria-describedby="{key}-error"'

    pending_message = ""
    if retry:
        pending_message = (
            '<p role="status">Verification is pending. We could not check the ASC registry '
            'on your last attempt. Your details are saved. Retry later without entering '
            'them again, or correct them below.</p>'
        )
    if submitted and not errors:
        return _registration_review(request, context, customer_account_id,
                                    number=number, state=state)
    action = _REGISTRATION_PATH + "?" + urlencode({"customer_account_id": customer_account_id})
    options = "".join(
        f'<option value="{code}"{" selected" if state == code else ""}>{escape(label)} ({code})</option>'
        for code, label in _APPRAISER_JURISDICTIONS
    )
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Appraiser registration | UAD 3.6</title>
<style>
body {{ margin:0; background:#f4f7fa; color:#183144; font:1rem/1.5 system-ui,sans-serif }}
main {{ max-width:32rem; margin:6vh auto; padding:2rem; background:white;
        border-top:4px solid #11695e; box-shadow:0 4px 20px #102d4110 }}
h1 {{ font-size:1.65rem; margin:.4rem 0 1rem }}
label {{ display:block; margin:1.25rem 0 .4rem; font-weight:600 }}
input,select {{ box-sizing:border-box; width:100%; padding:.7rem; font:inherit;
                border:1px solid #687b89; border-radius:.3rem; background:white }}
:focus-visible {{ outline:3px solid #11695e; outline-offset:2px }}
button {{ margin-top:1.5rem; padding:.75rem 1.2rem; background:#11695e; color:white;
          font:inherit; border:0; border-radius:.3rem; cursor:pointer }}
[role="alert"] {{ color:#98251f; margin:.4rem 0 }}
[aria-invalid="true"] {{ border:2px solid #98251f }}
</style>
</head>
<body>
<main>
<strong>UAD 3.6</strong>
<h1>Appraiser registration</h1>
<p>Your name in the ASC National Registry must match the name on your account.</p>
<p>Account name<br><strong>{escape(context["display_name"])}</strong></p>
{field_error("registry")}
{pending_message}
<form method="post" action="{escape(action)}">
<label for="license-number">License number</label>
<input id="license-number" name="license_number" type="text" autocomplete="off"
       value="{escape(number, quote=True)}" autocapitalize="none" spellcheck="false"
       {error_attributes("license")} required>
{field_error("license")}
<label for="issuing-state">Issuing state or jurisdiction</label>
<select id="issuing-state" name="issuing_state" {error_attributes("state")} required>
<option value="" disabled{"" if state else " selected"}>Choose a state or jurisdiction</option>
{options}
</select>
{field_error("state")}
<button type="submit">{"Retry lookup" if retry else "Look up license"}</button>
</form>
</main>
</body>
</html>""",
        status_code=503 if registry_unavailable else (422 if errors else 200),
        # Send Origin on same-origin form POSTs. Never send a referrer off-site.
        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "same-origin",
                 "Content-Security-Policy": "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"},
    )


_LOGIN_COOKIE = "__Secure-uad-login"
_LOGIN_TTL = 600


def _login_context(request, base):
    credentials = credentials_for(request)
    callback = f"https://dynamicontology.com{base}/auth/callback"
    if not credentials.get("WORKOS_CLIENT_ID") or credentials.get("WORKOS_REDIRECT_URI") != callback:
        raise HTTPException(503, "Invalid sign-in callback configuration.")
    return credentials["WORKOS_CLIENT_ID"], callback


def _login_key(state, browser):
    return hashlib.sha256(f"{state}:{browser}".encode()).hexdigest()


def _deployment_login(request, base):
    import re

    values = request.query_params.getlist("return_to")
    destination = values[0] if values else base + "/"
    path = destination.partition("?")[0]
    if (len(values) > 1 or len(destination) > 2048 or not path.startswith(base + "/")
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", path)
            or any(part in (".", "..") for part in path.split("/"))
            or not destination.isprintable() or "#" in destination):
        raise HTTPException(400, "Invalid sign-in destination.")
    state = secrets.token_urlsafe(32)
    browser = secrets.token_urlsafe(32)
    client, callback = _login_context(request, base)
    response = _hosted_sign_in(request, state=state)
    now = int(time.time())
    with CustomerValidationStore().connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS hosted_login_returns (
            token TEXT PRIMARY KEY, client TEXT NOT NULL, callback TEXT NOT NULL,
            destination TEXT NOT NULL, expires INTEGER NOT NULL)""")
        db.execute("DELETE FROM hosted_login_returns WHERE expires <= ?", (now,))
        db.execute("INSERT INTO hosted_login_returns VALUES (?, ?, ?, ?, ?)",
                   (_login_key(state, browser), client, callback, destination, now + _LOGIN_TTL))
    response.set_cookie(_LOGIN_COOKIE, browser, path=base, secure=True, httponly=True,
                        samesite="lax", max_age=_LOGIN_TTL)
    response.headers["Cache-Control"] = "no-store"
    return response


def _consume_login(request, base):
    client, callback = _login_context(request, base)
    states = request.query_params.getlist("state")
    browser = request.cookies.get(_LOGIN_COOKIE)
    invalid = HTTPException(400, "Sign-in could not be confirmed. Please start again.")
    if not browser or len(states) != 1 or len(states[0]) != 43:
        raise invalid
    with CustomerValidationStore().connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hosted_login_returns'").fetchone():
            raise invalid
        row = db.execute("""DELETE FROM hosted_login_returns
            WHERE token=? AND client=? AND callback=? AND expires > ?
            RETURNING destination""",
            (_login_key(states[0], browser), client, callback, int(time.time()))).fetchone()
    if row is None:
        raise invalid
    return row[0]


@router.get("/login")
def start_customer_sign_in(request: Request):
    base = request.scope.get("root_path", "").rstrip("/")
    response = _deployment_login(request, base) if base in ("/uad", "/uad-qa") else _hosted_sign_in(request)
    if _REGISTRATION_COOKIE in request.cookies:
        clear_registration_return(response)
    return response


def _hosted_sign_in(request: Request, *, state: str | None = None):
    from app import main

    required = ("WORKOS_API_KEY", "WORKOS_CLIENT_ID", "WORKOS_COOKIE_PASSWORD", "WORKOS_REDIRECT_URI")
    if any(not credentials_for(request).get(name, "").strip() for name in required):
        raise HTTPException(503, "Hosted sign-in is not configured in the running server.")
    workos = main.WorkOSClient(
        api_key=credentials_for(request)["WORKOS_API_KEY"], client_id=credentials_for(request)["WORKOS_CLIENT_ID"],
    )
    authorization_url = workos.user_management.get_authorization_url(
        provider="authkit", redirect_uri=credentials_for(request)["WORKOS_REDIRECT_URI"],
        **({"state": state} if state is not None else {}),
    )
    return RedirectResponse(authorization_url, status_code=303)


@router.get("/account/context")
def get_customer_account_context(request: Request):
    return _account_context(request, landing_only=True)


@router.get("/validation-cycles")
def list_account_validation_cycles(request: Request, customer_account_id: str):
    context = _account_context(request)
    _selected_account(context, customer_account_id)
    return {
        "customer_account_id": customer_account_id,
        "cycles": CustomerValidationStore().cycles_for_account(customer_account_id),
    }


@router.get("/validation/developer/", response_class=HTMLResponse)
def developer_validation_page(request: Request):
    """Expose technical tools only under the configured Developer experience."""
    from app import main
    from app.api.routes import active_experience

    profile = active_experience(request)
    if not (profile.shows_pipeline_stages and profile.shows_technical_artifacts
            and profile.shows_developer_diagnostics):
        raise HTTPException(403, "Developer validation tools are not enabled by the active experience configuration.")
    content = (main.SITE_DIRECTORY / "validation" / "index.html").read_text(encoding="utf-8")
    content = content.replace("<head>", '<head><base href="/validation/">', 1)
    content = content.replace('<body data-operating-mode="demo">', '<body data-experience="developer">', 1)
    content = content.replace('role="status">Demo Mode</p>', 'role="status">Developer experience</p>', 1)
    content = content.replace('href="index.html" aria-current="page"', 'href="/validation/developer/" aria-current="page"', 1)
    return HTMLResponse(content, headers={"Cache-Control": "no-store"})


@router.get("/validation/", response_class=HTMLResponse)
def account_validation_page(request: Request, customer_account_id: str | None = None, validation_cycle_id: str | None = None):
    from app import main

    # IT-46R4S1: signed-in customers use the same integrated upload API
    # that already enforces their verified identity and local account link.
    # This presentation marker grants no authorization; POST verifies again.
    if not customer_account_id:
        page_path = main.SITE_DIRECTORY / "validation" / "index.html"
        client_id = credentials_for(request).get("WORKOS_CLIENT_ID")
        redirect_uri = credentials_for(request).get("WORKOS_REDIRECT_URI")
        if (request.cookies.get(main.session_cookie_name(session_cookie_path(request))) and client_id and redirect_uri
                and credentials_for(request).get("WORKOS_API_KEY") and credentials_for(request).get("WORKOS_COOKIE_PASSWORD")):
            workos = main.WorkOSClient(
                api_key=credentials_for(request).get("WORKOS_API_KEY"), client_id=client_id,
            )
            identity = main._authenticated_workos_user(request, workos)
            links = getattr(request.app.state, "workos_identity_account_links", {})
            if identity and links.get(str(identity["id"])):
                content = page_path.read_text(encoding="utf-8")
                content = content.replace(
                    '<body data-operating-mode="demo">',
                    '<body data-operating-mode="demo" data-validation-upload="integrated">',
                    1,
                )
                return HTMLResponse(content, headers={
                    "Cache-Control": "no-store", "Vary": "Cookie",
                })
        # Anonymous Demo visitors retain their existing entry behavior.
        return FileResponse(page_path, headers={"Vary": "Cookie"})
    try:
        context = _account_context(request)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        # IT-64R1S3: browser entry needs an actionable authentication challenge.
        # API routes retain their JSON denial; account lookup and cycle creation
        # do not run for this challenge. Do not echo an unverified account ID.
        response = HTMLResponse('''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in for account validation</title>
<link rel="stylesheet" href="/assets/css/site.css"></head>
<body><main class="content-section">
<h1>Sign in for account validation</h1>
<p>Sign in to request a validation cycle for your customer account.</p>
<p>No validation cycle or report submission has been created.</p>
<p><a href="/login">Sign in</a></p>
<p><a href="/">Home</a></p>
</main></body></html>''', status_code=401, headers={"Cache-Control": "no-store"})
        if request.cookies.get(main.session_cookie_name(session_cookie_path(request))):
            response.delete_cookie(
                main.session_cookie_name(session_cookie_path(request)), path=session_cookie_path(request), secure=True,
                httponly=True, samesite="lax",
            )
        return response
    if validation_cycle_id:
        from app.api.account_validation_cycles import result_page
        account = next((a for a in context["accounts"]
                        if a["customer_account_id"] == customer_account_id), None)
        if account and account["can_validate"]:
            return result_page(context, customer_account_id, validation_cycle_id)
        if (account and context["operating_mode"] != OperatingMode.DEMO.value
                and CustomerAccountRole.REVIEWER.value in account["roles"]):
            return result_page(context, customer_account_id, validation_cycle_id, review_only=True)
        raise HTTPException(403, "Review access is required for this account.")
    account = _selected_account(context, customer_account_id)
    from app.services import account_cycle_validation as cycles, pending_submissions

    # Read funding and pending metadata from the same snapshot.
    pending = []
    with CustomerValidationStore().connection() as db:
        db.execute("BEGIN")
        available_credits = cycles.account_credit_balance(db, customer_account_id).available
        if available_credits > 0:
            pending = pending_submissions.pending_offers(
                db, account_id=customer_account_id, actor_id=context["user_account_id"],
                policy=getattr(request.app.state, "pending_submission_policy", None),
                key=getattr(request.app.state, "pending_submission_key", None),
                now=cycles.now(),
            )
    offers = ""
    if pending:
        cards = []
        for index, item in enumerate(pending):
            reference = escape(item.submission_id, quote=True)
            cards.append(
                f'<li>Submission {reference} is eligible for resumption. '
                f'<button type="button" data-testid="resume-pending-submission" '
                f'data-pending-submission-id="{reference}" popovertarget="review-{index}">'
                'Resume validation</button>'
                f'<section popover id="review-{index}"><h3>Review pending submission</h3>'
                f'<p>Submission {reference}</p><p>Retained until {escape(item.deadline)}.</p>'
                '<p>Confirm to start validation using one credit.</p>'
                f'<button type="button" data-confirm-resume="{reference}">Confirm validation</button>'
                '<p role="status"></p>'
                f'<button type="button" popovertarget="review-{index}" '
                'popovertargetaction="hide">Close</button></section></li>'
            )
        offers = '<section><h2>Pending submissions</h2><ul>' + "".join(cards) + '</ul></section>'
    warning = _low_credit_warning(
        context, account, available_credits,
        getattr(request.app.state, "low_credit_threshold", None),
    )
    validation_disabled = '' if available_credits else 'disabled'
    query = urlencode({"customer_account_id": customer_account_id})
    base = request.scope.get("root_path", "").rstrip("/")
    return HTMLResponse(f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Account report validation</title><link rel="stylesheet" href="{base}/assets/css/site.css"></head>
<body><main class="content-section">
<h1>Account report validation</h1>
<form method="post" action="{base}/logout"><button type="submit">Sign out</button></form>
<p id="authenticated-user" data-user-account-id="{escape(context['user_account_id'])}">
Signed in as {escape(context['display_name'])}</p>
<p id="selected-customer-account" data-customer-account-id="{escape(customer_account_id)}">
Customer account: {escape(account['label'])}</p>
<p id="operating-mode" data-operating-mode="{escape(context['operating_mode'])}">
{escape(context['operating_mode'].title())} mode</p>
{warning}
{offers}
<button type="button" id="new-cycle-action" aria-controls="new-cycle-preparation" aria-expanded="false">
New validation cycle</button>
<section id="new-cycle-preparation" hidden><h2>Prepare a new validation cycle</h2>
<p>Choose the report you intend to validate. No cycle is created by opening this page.</p>
<label for="new-report">Appraisal XML report</label><input id="new-report" type="file" accept=".xml">
<p>Available validation credits: {available_credits}</p>
<button type="button" id="submit-new-cycle" {validation_disabled}>Validate Appraisal</button>
<p id="submission-status" role="status"></p></section>
<p><a href="{base}/validation-cycles?{escape(query)}">View recorded validation cycles</a></p>
<p><a href="{base}/">Home</a></p>
</main><script>
for (const button of document.querySelectorAll('[data-confirm-resume]')) {{
  button.addEventListener('click', async () => {{
    const status = button.nextElementSibling;
    const account = document.getElementById('selected-customer-account').dataset.customerAccountId;
    button.disabled = true;
    status.textContent = 'Validating the retained report.';
    try {{
      const url = '{base}/pending-submissions/' + encodeURIComponent(button.dataset.confirmResume)
        + '/resume?customer_account_id=' + encodeURIComponent(account);
      const response = await fetch(url, {{
        method: 'POST', headers: {{'Content-Type': 'application/json', 'Idempotency-Key': crypto.randomUUID()}},
        body: JSON.stringify({{customer_account_id: account}})
      }});
      const result = await response.json();
      if (!response.ok || !result.validation_cycle_id) {{
        status.textContent = result.detail || 'Check cycle history before retrying.';
        return;
      }}
      window.location.assign('{base}/validation/?customer_account_id=' + encodeURIComponent(account)
        + '&validation_cycle_id=' + encodeURIComponent(result.validation_cycle_id));
    }} catch {{
      status.textContent = 'Check cycle history before retrying.';
    }}
  }});
}}
document.getElementById('new-cycle-action').addEventListener('click', (event) => {{
  document.getElementById('new-cycle-preparation').hidden = false;
  event.currentTarget.setAttribute('aria-expanded', 'true');
}});
document.getElementById('submit-new-cycle').addEventListener('click', async (event) => {{
  const file = document.getElementById('new-report').files[0];
  const status = document.getElementById('submission-status');
  if (!file) {{ status.textContent = 'Choose an appraisal XML report.'; return; }}
  event.currentTarget.disabled = true;
  status.textContent = 'Validating the reportâ€¦';
  try {{
    const account = document.getElementById('selected-customer-account').dataset.customerAccountId;
    const response = await fetch('{base}/validation-cycles?customer_account_id=' + encodeURIComponent(account), {{
      method: 'POST', headers: {{'Content-Type': 'application/json', 'Idempotency-Key': crypto.randomUUID()}},
      body: JSON.stringify({{customer_account_id: account, package_name: file.name, xml_text: await file.text()}})
    }});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || 'Validation could not complete.');
    window.location.assign('{base}/validation/?customer_account_id=' + encodeURIComponent(account)
      + '&validation_cycle_id=' + encodeURIComponent(result.validation_cycle_id));
  }} catch (error) {{
    status.textContent = error.message;
    document.getElementById('submit-new-cycle').disabled = false;
  }}
}});
</script></body></html>''', headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})


from app.api.account_validation_cycles import router as account_cycle_router
router.include_router(account_cycle_router)


# IT-67R1S1: approved server-owned catalog. Amounts are integer USD cents.
# Changes to these terms require a new catalog version.
_CREDIT_CATALOG_VERSION = "1"
_CREDIT_CATALOG_CURRENCY = "USD"
_CREDIT_PACKAGES = (
    ("uad-credits-100", 100, 50000),
    ("uad-credits-500", 500, 210000),
    ("uad-credits-1000", 1000, 400000),
)


def _can_purchase_credits(context, account, customer_account_id):
    return _can_access_billing(
        context, account, customer_account_id, CustomerAccountActivity.PURCHASE_VALIDATION_CREDITS,
    )


def _can_access_billing(context, account, customer_account_id, activity):
    return not (
        account is None
        or context["operating_mode"] != OperatingMode.STANDARD.value
        or not any(
            authorize_customer_activity(
                CustomerAccountMembership(
                    human_user_id=context["user_account_id"],
                    customer_account_id=customer_account_id,
                    role=CustomerAccountRole(role),
                    active=True,
                ),
                customer_account_id,
                activity,
            ).result is AuthorizationResult.ALLOWED
            for role in account["roles"]
        )
    )


def _low_credit_warning(context, account, available, threshold):
    """IT-80R3S4. Only an explicit nonnegative integer enables the warning."""
    if type(threshold) is not int or threshold < 0 or available > threshold:
        return ""
    account_id = account["customer_account_id"]
    if available == 0:
        message = "No validation credits remain."
    else:
        unit = "credit" if available == 1 else "credits"
        message = f"Validation credits are running low. You have {available} {unit} left."
    if _can_purchase_credits(context, account, account_id):
        query = urlencode({"customer_account_id": account_id})
        action = f'<a href="/credit-packages?{escape(query)}">View credit packages</a>'
    else:
        action = "Contact your billing administrator to add credits."
    return (
        '<aside role="status" data-testid="low-credit-warning">'
        f'<p><strong>{message}</strong> {action}</p></aside>'
    )


def _billing_account(request: Request, customer_account_id: str):
    context = _account_context(request)
    account = next(
        (item for item in context["accounts"]
         if item["customer_account_id"] == customer_account_id),
        None,
    )
    if not _can_purchase_credits(context, account, customer_account_id):
        raise HTTPException(
            403, "Active credit-purchasing permission in this customer account is required."
        )

    return context, account


@router.get("/account/invoices/{invoice_id}")
def get_account_invoice(request: Request, invoice_id: str, customer_account_id: str):
    headers = {"Cache-Control": "private, no-store"}
    context = _account_context(request)
    account = next((a for a in context["accounts"]
                    if a["customer_account_id"] == customer_account_id), None)
    if not _can_access_billing(
        context, account, customer_account_id,
        CustomerAccountActivity.VIEW_PAYMENT_REFUND_AND_INVOICE_HISTORY,
    ):
        raise HTTPException(403, "Invoice access denied.", headers=headers)

    with CustomerValidationStore().connection() as db:
        invoice = db.execute(
            """SELECT invoice_id, customer_account_id, amount_cents, currency
               FROM account_invoices WHERE customer_account_id=? AND invoice_id=?""",
            (customer_account_id, invoice_id),
        ).fetchone()
    if invoice is None:
        raise HTTPException(404, "Invoice not found.", headers=headers)
    return JSONResponse(content=dict(invoice), headers=headers)


def _credit_history_html(db, account_id, available):
    """Render account-owned ledger evidence without returning raw event documents."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cv_credit_history'"
    ).fetchone():
        return ""

    entries = db.execute(
        """SELECT event_id, document FROM cv_credit_history
           WHERE json_extract(document, '$.customer_account_id') = ?
           ORDER BY event_id""", (account_id,),
    )
    fields = {
        "introductory_credits_granted": ("Grant", "onboarding_event"),
        "purchased_credits_issued": ("Purchase", "purchase_id"),
        "validation_credits_issued": ("Purchase", "payment_id"),
        "validation_credit_consumed": ("Consumption", "validation_cycle_id"),
        "validation_credit_restored": ("Restoration", "validation_cycle_id"),
        "credit_adjustment": ("Adjustment", "adjustment_id"),
        "refund_credits_held": ("Refund hold", "idempotency_key"),
        "refund_completed": ("Refund", "refund_id"),
        "refund_failed": ("Refund failed", "refund_id"),
        "refund_hold_released": ("Refund hold released", "idempotency_key"),
        "dispute_credits_held": ("Dispute hold", "dispute_id"),
        "dispute_credits_released": ("Dispute hold released", "dispute_id"),
        "dispute_credits_removed": ("Disputed credits removed", "dispute_id"),
    }
    rows = []
    seen = set()
    total = 0
    for event_id, document in entries:
        event = json.loads(document)
        kind = event.get("kind") or event.get("event_type")
        if kind not in fields:
            continue
        label, origin_key = fields[kind]
        quantity = event.get("quantity")
        if type(quantity) is not int:
            continue
        # Show changes in available credits. Settlement normally closes a hold
        # whose deduction is already visible in the ledger.
        if kind in ("validation_credit_consumed", "refund_credits_held", "dispute_credits_held"):
            quantity = -abs(quantity)
        elif kind in ("refund_completed", "refund_failed"):
            quantity = 0
        elif kind == "dispute_credits_removed":
            # A late failed refund has a matching release to offset, unlike
            # units already deducted by the original dispute hold.
            quantity = -abs(quantity) if event.get("refund_id") else 0
        origin = event.get(origin_key)
        if not origin and label == "Grant":
            origin = event.get("invitation_id")
        if not isinstance(origin, str) or not origin.strip():
            origin = "Reference unavailable"
        # A correction can reference only an earlier entry in this account.
        corrects = event.get("corrects_event_id")
        link = ""
        if label == "Adjustment" and type(corrects) is int and corrects in seen:
            link = f'<a href="#credit-event-{corrects}">{corrects}</a>'
        seen.add(event_id)
        total += quantity
        rows.append(
            f'<tr id="credit-event-{event_id}" data-testid="credit-history-entry">'
            f'<th scope="row" data-testid="history-id">{event_id}</th>'
            f'<td>{escape(str(event.get("effective_at") or "Unknown"))}</td>'
            f'<td data-testid="history-kind">{label}</td>'
            f'<td data-testid="history-quantity">{quantity:+d}</td>'
            f'<td data-testid="history-origin">{escape(origin)}</td>'
            f'<td data-testid="history-corrects">{link}</td></tr>'
        )
    if not rows:
        return ""
    difference = available - total
    note = ""
    if difference:
        note = (
            f"<p>Recorded changes total {total} credits. The available balance differs "
            f"by {difference:+d} credits. Availability restrictions or lots without "
            "recorded issuance can affect this difference.</p>"
        )
    return (
        '<section data-testid="credit-history" aria-labelledby="credit-history-title">'
        '<h2 id="credit-history-title">Credit history</h2>'
        '<div style="overflow-x:auto"><table><thead><tr>'
        '<th scope="col">Entry</th><th scope="col">Recorded at</th>'
        '<th scope="col">Activity</th><th scope="col">Credit change</th>'
        '<th scope="col">Origin</th><th scope="col">Corrects entry</th>'
        '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'
        + note + '</section>'
    )


def _qa_checkout_page(request: Request) -> bool:
    return (session_cookie_path(request) == "/uad-qa"
            and os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower() == "qa")


@router.get("/credit-packages", response_class=HTMLResponse)
def credit_package_catalog(request: Request, customer_account_id: str):
    """Display approved package terms to an authorized account billing user."""
    return_notice = ""
    if _qa_checkout_page(request) and request.query_params.get("checkout") in {"success", "cancel"}:
        return_notice = (
            "<p role='status'>This sandbox transaction was simulated. "
            "No real payment was taken.</p>"
        )
    context, account = _billing_account(request, customer_account_id)
    from app.services.account_cycle_validation import account_credit_balance

    can_review = any(
        authorize_customer_activity(
            CustomerAccountMembership(
                human_user_id=context["user_account_id"],
                customer_account_id=customer_account_id,
                role=CustomerAccountRole(role),
                active=True,
            ),
            customer_account_id,
            CustomerAccountActivity.VIEW_CREDIT_BALANCES_AND_LEDGER_ACTIVITY,
        ).result is AuthorizationResult.ALLOWED
        for role in account["roles"]
    )
    with CustomerValidationStore().connection() as db:
        # Use one read snapshot even when another user is purchasing credits.
        db.execute("BEGIN")
        balance = account_credit_balance(db, customer_account_id)
        history = _credit_history_html(db, customer_account_id, balance.available) if can_review else ""
    expired = (
        f"<p>Expired complimentary credits: {balance.expired_complimentary}. "
        "These credits are excluded from your available balance.</p>"
        if balance.expired_complimentary else ""
    )
    other = (
        f"<p>Credits with unrecorded or unclear origin: {balance.unclassified}</p>"
        if balance.unclassified else ""
    )

    rows = []
    for package_id, quantity, price_cents in _CREDIT_PACKAGES:
        dollars, cents = divmod(price_cents, 100)
        price = f"${dollars:,}.{cents:02d}"
        rows.append(f'''<tr data-testid="credit-package">
<th scope="row" data-testid="package-id">{escape(package_id)}</th>
<td data-testid="credit-quantity">{quantity:,}</td>
<td data-testid="total-price">{price}</td>
</tr>''')
    return HTMLResponse(f'''<!doctype html>
<html lang="en">
<head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Validation credit packages â€” UAD</title>
<link rel="stylesheet" href="/assets/css/site.css"></head>
<body><main class="content-section">
<h1>Validation credit packages</h1>{return_notice}
<p>Customer account: {escape(account['label'])}</p>
<section aria-labelledby="credit-balance-heading">
<h2 id="credit-balance-heading">Current credit balance</h2>
<p>Available validation credits: <strong data-testid="available-credit-balance">{balance.available}</strong></p>
<p>Purchased credits: <strong data-testid="available-purchased-credits">{balance.purchased}</strong></p>
<p>Complimentary credits: <strong data-testid="available-complimentary-credits">{balance.complimentary}</strong></p>
{other}
{expired}
</section>
<section data-testid="credit-package-catalog" aria-label="Available credit packages">
<p>Catalog version: <span data-testid="catalog-version">{escape(_CREDIT_CATALOG_VERSION)}</span></p>
<p>Currency: <span data-testid="catalog-currency">{escape(_CREDIT_CATALOG_CURRENCY)}</span></p>
<table>
<caption>Credit quantities and total package prices</caption>
<thead><tr><th scope="col">Package</th><th scope="col">Credits</th>
<th scope="col">Total price (USD)</th></tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
<p>Viewing these packages does not start a payment or add credits.</p>
</section>
{history}
<p><a href="/">Home</a></p>
</main></body></html>''', headers={"Cache-Control": "no-store", "Vary": "Cookie"})

# Configurable default; each quote records its own fixed expiry at creation.
_QUOTE_VALIDITY_SECONDS = int(os.environ.get("UAD_QUOTE_VALIDITY_SECONDS", "900"))


def _quote_now():
    return datetime.now(timezone.utc)


@router.post("/credit-transfers", status_code=403)
def deny_customer_credit_transfer(request: Request):
    """Customer credits stay with the issuing account, even under common ownership."""
    _account_context(request)
    require_same_origin_payment_request(request)
    # No customer role permits transfers. Do not look up either lot or destination.
    raise HTTPException(
        403, "Credits cannot be transferred between customer accounts.",
        headers={"Cache-Control": "no-store"},
    )


class CreditQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_account_id: str = Field(min_length=1)
    package_id: str = Field(min_length=1)


class CreditQuoteAcceptance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_account_id: str = Field(min_length=1)


def _initialize_quotes(db):
    db.execute("""CREATE TABLE IF NOT EXISTS credit_purchase_quotes (
        quote_id TEXT PRIMARY KEY,
        customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
        document TEXT NOT NULL
    )""")


def _stored_quote(db, quote_id, customer_account_id):
    row = db.execute(
        "SELECT document FROM credit_purchase_quotes "
        "WHERE quote_id=? AND customer_account_id=?",
        (quote_id, customer_account_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Purchase quote not found in this customer account.")
    return json.loads(row["document"])


def _quote_response(quote, status_code=200):
    return JSONResponse(quote, status_code=status_code,
                        headers={"Cache-Control": "no-store", "Vary": "Cookie"})


@router.post("/credit-quotes", status_code=201)
def create_credit_quote(request: Request, payload: CreditQuoteRequest):
    context, account = _billing_account(request, payload.customer_account_id)
    require_same_origin_payment_request(request)
    package = next((p for p in _CREDIT_PACKAGES if p[0] == payload.package_id), None)
    if package is None:
        raise HTTPException(404, "Credit package not found in the current catalog.")
    if _QUOTE_VALIDITY_SECONDS <= 0:
        raise HTTPException(503, "Quote validity configuration must be positive.")
    package_id, quantity, price_cents = package
    now = _quote_now()
    quote = {
        "quote_id": str(uuid4()),
        "customer_account_id": payload.customer_account_id,
        "created_by": context["user_account_id"],
        "package_id": package_id,
        "quantity": quantity,
        "price_cents": price_cents,
        "currency": _CREDIT_CATALOG_CURRENCY,
        "catalog_version": _CREDIT_CATALOG_VERSION,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=_QUOTE_VALIDITY_SECONDS)).isoformat(),
        "status": "offered",
        "accepted_at": None,
        "accepted_by": None,
    }
    with CustomerValidationStore().connection() as db:
        _initialize_quotes(db)
        db.execute(
            "INSERT INTO credit_purchase_quotes VALUES (?, ?, ?)",
            (quote["quote_id"], payload.customer_account_id, json.dumps(quote)),
        )
    return _quote_response(quote, 201)


@router.get("/credit-quotes/{quote_id}")
def get_credit_quote(request: Request, quote_id: str, customer_account_id: str):
    _billing_account(request, customer_account_id)
    with CustomerValidationStore().connection() as db:
        _initialize_quotes(db)
        quote = _stored_quote(db, quote_id, customer_account_id)
    # Reading a historical quote never reprices, accepts, or extends it.
    return _quote_response(quote)


@router.get("/credit-quotes/{quote_id}/confirm", response_class=HTMLResponse)
def confirm_credit_quote(request: Request, quote_id: str, customer_account_id: str):
    _billing_account(request, customer_account_id)
    with CustomerValidationStore().connection() as db:
        _initialize_quotes(db)
        quote = _stored_quote(db, quote_id, customer_account_id)
    cents = quote["price_cents"]
    action = ""
    if _qa_checkout_page(request):
        action = """
<button type="button" id="sandbox-checkout">Accept quote and continue to sandbox checkout</button>
<p role="alert" id="checkout-error"></p>
<script>
const button = document.getElementById("sandbox-checkout");
button.addEventListener("click", async () => {
    button.disabled = true;
    const error = document.getElementById("checkout-error");
    error.textContent = "";
    try {
        const headers = {"Content-Type": "application/json"};
        const account = new URLSearchParams(location.search).get("customer_account_id");
        const accepted = await fetch("./accept", {
            method: "POST", headers, redirect: "error",
            body: JSON.stringify({customer_account_id: account})
        });
        if (!accepted.ok) throw new Error();
        const quote = await accepted.json();
        const checkout = await fetch("../../credit-checkouts", {
            method: "POST", redirect: "error",
            headers: {...headers, "Idempotency-Key": "qa-checkout-" + quote.quote_id},
            body: JSON.stringify({customer_account_id: account, quote_id: quote.quote_id})
        });
        if (!checkout.ok) throw new Error();
        const result = await checkout.json();
        if (!result.checkout_url || result.quote_id !== quote.quote_id) throw new Error();
        location.assign(result.checkout_url);
    } catch {
        error.textContent = "Sandbox checkout could not start. Review your quote and try again.";
        button.disabled = false;
    }
});
</script>"""
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Checkout confirmation | UAD</title></head><body>
<main><h1>Checkout confirmation</h1>
<p>{int(quote["quantity"])} credits for {cents // 100}.{cents % 100:02d} {escape(quote["currency"].upper())}</p>
{action}
<a href="../../credit-packages?{urlencode(dict(customer_account_id=customer_account_id))}">Back to credit packages</a>
</main></body></html>""", headers={"Cache-Control": "private, no-store"})


@router.post("/credit-quotes/{quote_id}/accept")
def accept_credit_quote(request: Request, quote_id: str, payload: CreditQuoteAcceptance):
    context, account = _billing_account(request, payload.customer_account_id)
    require_same_origin_payment_request(request)
    with CustomerValidationStore().connection() as db:
        _initialize_quotes(db)
        # Serialize acceptance so concurrent requests preserve the first actor
        # and timestamp. Read the clock after acquiring the write lock.
        db.execute("BEGIN IMMEDIATE")
        quote = _stored_quote(db, quote_id, payload.customer_account_id)
        now = _quote_now()
        if now >= datetime.fromisoformat(quote["expires_at"]):
            raise HTTPException(409, detail={
                "code": "quote_expired",
                "message": "This quote has expired. Request and accept a new quote.",
            })
        if quote["status"] == "offered":
            quote["status"] = "accepted"
            quote["accepted_at"] = now.isoformat()
            quote["accepted_by"] = context["user_account_id"]
            db.execute(
                "UPDATE credit_purchase_quotes SET document=? "
                "WHERE quote_id=? AND customer_account_id=?",
                (json.dumps(quote), quote_id, payload.customer_account_id),
            )
        # The catalog is deliberately not consulted here. Acceptance uses
        # the recorded terms and neither starts checkout nor issues credits.
    return _quote_response(quote)


# A payment-provider adapter must be explicitly configured by the application.
# There is no simulated checkout fallback in production.
_checkout_provider = None

# ADR-0024 rules 5 and 6 (IS-4R2S3): UAD_PAYMENT_ENVIRONMENT selects which
# provider credentials are valid. Credentials that belong to another
# environment are never substituted; the operation fails closed with 503.


def _provider_failure(operation, error, **identifiers):
    """Record a provider failure safely and return its diagnostic id (IS-4R3S1).

    Provider exceptions may contain credentials, card data or tokens, so only
    the exception type, the operation and safe identifiers are logged; the
    exception text and traceback are never recorded or returned.
    """
    import logging

    diagnostic_id = uuid4().hex
    safe = {name: value for name, value in identifiers.items() if value is not None}
    logging.getLogger("uad.payments").warning(
        "Payment provider failure: operation=%s error_type=%s diagnostic_id=%s %s",
        operation,
        type(error).__name__,
        diagnostic_id,
        " ".join(f"{name}={value}" for name, value in sorted(safe.items())),
        extra={
            "event_type": "payment_provider_failure",
            "operation": operation,
            "error_type": type(error).__name__,
            "diagnostic_id": diagnostic_id,
            **safe,
        },
    )
    return diagnostic_id


def _payment_configuration(request: Request):
    """Return non-secret routing settings and credential availability only."""
    return (
        credentials_for(request).get(PAYMENT_ENVIRONMENT_SETTING, "").strip(),
        credentials_for(request).get(MERCHANT_SETTING, "").strip(),
        bool(credentials_for(request).get(PAYMENT_KEY, "").strip()),
        bool(credentials_for(request).get(SIGNING_SECRET, "").strip()),
    )


def _configuration_failure(request, operation, setting=None):
    """Expose only a correlation ID and capability, never provider values."""
    import logging

    diagnostic_id = uuid4().hex
    setting = setting or getattr(request.app.state, "_checkout_error_setting", None) or "UAD_PAYMENT_PROVIDER"
    logging.getLogger("uad.payments").warning(
        "Payment %s unavailable: check %s; diagnostic_id=%s",
        operation, setting, diagnostic_id,
        extra={"event_type": "payment_configuration_unavailable", "operation": operation,
               "setting": setting, "diagnostic_id": diagnostic_id},
    )
    return JSONResponse({
        "detail": f"Payment {operation} is unavailable due to provider configuration.",
        "diagnostic_id": diagnostic_id,
    }, status_code=503, headers={"Cache-Control": "no-store"})


def _payment_unavailable(request: Request, provider, *, notification=False):
    import logging

    configured, merchant, has_key, has_signing_secret = _payment_configuration(request)
    if configured in {"sandbox", "production"} and configured == getattr(provider, "merchant_environment", None):
        if not merchant or merchant != getattr(provider, "merchant_account_id", None):
            return True
        return not (has_signing_secret if notification else has_key)
    diagnostic_id = uuid4().hex
    logging.getLogger("uad.payments").warning(
        "Payment operation prevented: provider credentials do not match %s; diagnostic_id=%s",
        PAYMENT_ENVIRONMENT_SETTING,
        diagnostic_id,
        extra={
            "event_type": "payment_environment_mismatch",
            "setting": PAYMENT_ENVIRONMENT_SETTING,
            "diagnostic_id": diagnostic_id,
        },
    )
    return True


class CreditCheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_account_id: str = Field(min_length=1)
    quote_id: str = Field(min_length=1)


def _initialize_purchases(db):
    db.execute("""CREATE TABLE IF NOT EXISTS credit_purchases (
        purchase_id TEXT PRIMARY KEY,
        customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
        document TEXT NOT NULL
    )""")


def _initialize_checkout_requests(db):
    db.execute("""CREATE TABLE IF NOT EXISTS credit_checkout_requests (
        customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
        idempotency_key TEXT NOT NULL,
        quote_id TEXT NOT NULL,
        purchase_id TEXT NOT NULL REFERENCES credit_purchases(purchase_id),
        PRIMARY KEY (customer_account_id, idempotency_key)
    )""")


def _checkout_outcome(purchase):
    return JSONResponse({
        "purchase_id": purchase["purchase_id"],
        "customer_account_id": purchase["customer_account_id"],
        "quote_id": purchase["quote_id"],
        "checkout_id": purchase["checkout_id"],
        "checkout_url": purchase["checkout_url"],
    }, status_code=201, headers={"Cache-Control": "no-store", "Vary": "Cookie"})


def _stored_purchase(db, purchase_id, customer_account_id):
    row = db.execute(
        "SELECT document FROM credit_purchases WHERE purchase_id=? AND customer_account_id=?",
        (purchase_id, customer_account_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Purchase not found in this customer account.")
    return json.loads(row["document"])


@router.get("/credit-purchases/{purchase_id}")
def get_credit_purchase(request: Request, purchase_id: str, customer_account_id: str):
    _billing_account(request, customer_account_id)
    with CustomerValidationStore().connection() as db:
        _initialize_purchases(db)
        purchase = _stored_purchase(db, purchase_id, customer_account_id)
    return _quote_response(purchase)


def _record_checkout_failure(purchase_id, account_id, code, message):
    """Preserve the first review reason without overwriting a concurrent success."""
    with CustomerValidationStore().connection() as db:
        db.execute("BEGIN IMMEDIATE")
        purchase = _stored_purchase(db, purchase_id, account_id)
        if purchase["checkout_id"] or purchase.get("checkout_failure"):
            return
        purchase["checkout_failure"] = {
            "code": code, "message": message, "recorded_at": _quote_now().isoformat(),
        }
        db.execute(
            "UPDATE credit_purchases SET document=? WHERE purchase_id=? AND customer_account_id=?",
            (json.dumps(purchase), purchase_id, account_id),
        )


def log_rejected_checkout_quantity(request: Request, body: dict):
    """Identify the package only from an authorized, account-scoped quote."""
    import logging
    import sqlite3

    account_id = body.get("customer_account_id")
    quote_id = body.get("quote_id")
    if not isinstance(account_id, str) or not isinstance(quote_id, str):
        return
    try:
        _billing_account(request, account_id)
        require_same_origin_payment_request(request)
        with CustomerValidationStore().connection() as db:
            quote = _stored_quote(db, quote_id, account_id)
    except (HTTPException, sqlite3.Error, json.JSONDecodeError):
        # A missing or inaccessible quote must not change the validation response.
        return
    logging.getLogger("uad.payments").warning(
        "Rejected client-supplied checkout quantity for package_id=%s", quote["package_id"],
        extra={"event_type": "checkout_quantity_rejected", "package_id": quote["package_id"]},
    )


class SuspendLiveSalesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=500)


def _live_sales_snapshot(db, merchant):
    # The latest committed transition is the state. Call under BEGIN IMMEDIATE.
    db.execute("""CREATE TABLE IF NOT EXISTS live_sales_audit (
        transition_id INTEGER PRIMARY KEY, merchant TEXT NOT NULL, document TEXT NOT NULL
    )""")
    row = db.execute("""SELECT transition_id, document FROM live_sales_audit
                        WHERE merchant=? ORDER BY transition_id DESC LIMIT 1""",
                     (merchant,)).fetchone()
    return (row[0], json.loads(row[1])["new_state"]) if row else (0, "active")


def _live_sales_state(db, merchant):
    return _live_sales_snapshot(db, merchant)[1]


def _live_sales_context(request):
    identity = _verified_identity(request)
    if not identity or not identity.get("id"):
        raise HTTPException(401, "Sign in required.")
    require_same_origin_payment_request(request)
    if identity.get("email_verified") is not True:
        raise HTTPException(403, "Permission denied.")
    provider = getattr(request.app.state, "_configured_checkout", None)
    merchant = getattr(provider, "merchant_account_id", None)
    if getattr(provider, "merchant_environment", None) != "production" or not merchant:
        raise HTTPException(503, "Live merchant unavailable.")
    return identity["id"], provider, merchant


def _live_sales_operator(db, identity_id, merchant, action):
    return db.execute("""
        SELECT u.user_account_id FROM entry_users u
        JOIN account_permission_grants g ON g.user_account_id=u.user_account_id
        JOIN entry_accounts a ON a.customer_account_id=g.customer_account_id
        JOIN persona_assignments p ON p.user_account_id=u.user_account_id
            AND p.scope=g.customer_account_id
        WHERE u.workos_user_id=? AND u.phone_verified=1 AND a.active=1
            AND p.persona_code='financial_operator' AND p.active=1
            AND g.permission=? AND g.active=1
    """, (identity_id, f"production:merchant:{merchant}:{action}_live_sales")).fetchone()


@router.post("/live-sales/suspend")
def suspend_live_sales(request: Request, payload: SuspendLiveSalesRequest):
    identity_id, _, merchant = _live_sales_context(request)
    with CustomerValidationStore().connection() as db:
        db.execute("BEGIN IMMEDIATE")
        operator = _live_sales_operator(db, identity_id, merchant, "suspend")
        if not operator:
            raise HTTPException(403, "Permission denied.")
        state = _live_sales_state(db, merchant)
        if state != "active":
            raise HTTPException(409, "Live sales already suspended.")
        transition = dict(merchant_environment="production", merchant_account_id=merchant,
                          actor_id=operator[0], reason=payload.reason, previous_state=state,
                          new_state="suspended", recorded_at=datetime.now(timezone.utc).isoformat())
        db.execute("INSERT INTO live_sales_audit (merchant, document) VALUES (?, ?)",
                   (merchant, json.dumps(transition)))
    return {"status": "suspended"}


class ResumeLiveSalesRequest(SuspendLiveSalesRequest):
    approved: bool = Field(default=False, strict=True)


@router.post("/live-sales/resume")
def resume_live_sales(request: Request, payload: ResumeLiveSalesRequest):
    identity_id, provider, merchant = _live_sales_context(request)
    store = CustomerValidationStore()
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        operator = _live_sales_operator(db, identity_id, merchant, "resume")
        reviewed = _live_sales_snapshot(db, merchant)

    # Provider reads must never hold the SQLite writer lock.
    blocker = "permission_denied"
    if operator:
        blocker = provider.live_sales_blocker(_CREDIT_PACKAGES, _CREDIT_CATALOG_CURRENCY)

    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        actor = db.execute("SELECT user_account_id FROM entry_users WHERE workos_user_id=?",
                           (identity_id,)).fetchone()
        if not actor:
            raise HTTPException(403, "Permission denied.")
        if not operator or operator[0] != actor[0] or not _live_sales_operator(db, identity_id, merchant, "resume"):
            blocker = "permission_denied"
        current = _live_sales_snapshot(db, merchant)
        _, state = current
        if current != reviewed or state != "suspended":
            blocker = blocker or "sales_state_changed"
        if not payload.approved:
            blocker = blocker or "approval_required"
        event = dict(merchant_environment="production", merchant_account_id=merchant,
                     actor_id=actor[0], reason=payload.reason, action="resume",
                     approved=payload.approved, outcome="denied" if blocker else "approved",
                     blocker=blocker, previous_state=state, new_state=state if blocker else "active",
                     recorded_at=datetime.now(timezone.utc).isoformat())
        db.execute("INSERT INTO live_sales_audit (merchant, document) VALUES (?, ?)",
                   (merchant, json.dumps(event)))
    if not blocker:
        return {"status": "active"}
    # Commit the denial before returning the error.
    raise HTTPException(403 if blocker == "permission_denied" else 409,
                        detail={"code": blocker, "message": "Live checkout remains suspended."})


@router.post("/credit-checkouts", status_code=201)
def start_credit_checkout(request: Request, payload: CreditCheckoutRequest):
    """Commit a pending purchase before requesting its hosted checkout.

    Checkout initiation does not confirm payment or issue credits. A provider
    failure leaves the pending record for reconciliation; it is not discarded.
    """
    from app.adapters.stripe_checkout import (
        CheckoutBindingError, MerchantChargesDisabled, MerchantMismatch,
        StripeProductionCheckout, StripeSandboxCheckout,
    )

    context, account = _billing_account(request, payload.customer_account_id)
    require_same_origin_payment_request(request)
    key = request.headers.get("Idempotency-Key")
    if key is not None and (not key.strip() or len(key) > 255):
        raise HTTPException(400, "Idempotency-Key must contain 1 to 255 characters.")
    provider = _checkout_provider
    if provider is None:
        provider = getattr(request.app.state, "_configured_checkout", None)
    # Use server-owned release evidence before creating or replaying a session.
    # Local provider simulations can run without a hosted deployment review.
    state = request.scope.get("state", {})
    if getattr(provider, "merchant_environment", None) == "production" and (
        state.get("shared_deployment") or "deployment_readiness" in state
    ):
        evidence = state.get("deployment_readiness")
        if (not isinstance(evidence, dict) or evidence.get("environment") != "production"
                or evidence.get("stripe_checkout_ready") is not True):
            raise HTTPException(503, "Live checkout is unavailable pending payment readiness.")
    with CustomerValidationStore().connection() as db:
        _initialize_quotes(db)
        _initialize_purchases(db)
        _initialize_checkout_requests(db)
        # Claim the key and record the pending purchase in one transaction.
        # Authorization above is repeated even for an existing outcome.
        db.execute("BEGIN IMMEDIATE")
        existing = None
        if key is not None:
            recorded = db.execute(
                "SELECT quote_id, purchase_id FROM credit_checkout_requests "
                "WHERE customer_account_id=? AND idempotency_key=?",
                (payload.customer_account_id, key),
            ).fetchone()
            if recorded is not None:
                # A quote is an immutable snapshot of the accepted terms.
                if recorded["quote_id"] != payload.quote_id:
                    raise HTTPException(409, detail={
                        "code": "idempotency_conflict",
                        "message": "This key already identifies a different purchase request.",
                    })
                existing = _stored_purchase(db, recorded["purchase_id"], payload.customer_account_id)
                if existing["checkout_id"] and existing["checkout_url"]:
                    # Replay does not depend on current catalog, quote expiry,
                    # or provider availability and performs no external call.
                    return _checkout_outcome(existing)
                # Only the configured adapter binds the provider key to the
                # durable purchase ID. Never replay a different merchant's request.
                if (not isinstance(provider, (StripeSandboxCheckout, StripeProductionCheckout))
                        or provider is not getattr(request.app.state, "_configured_checkout", None)
                        or existing["merchant_environment"] != provider.merchant_environment
                        or existing["merchant_account_id"] != provider.merchant_account_id
                        or existing["status"] != "pending" or existing.get("checkout_failure")
                        or existing["checkout_id"] or existing["checkout_url"]):
                    raise HTTPException(409, detail={
                        "code": "checkout_outcome_pending",
                        "purchase_id": existing["purchase_id"],
                        "message": "The original checkout requires reconciliation.",
                    })
        if provider is None:
            return _configuration_failure(request, "checkout")
        merchant_account_id = getattr(provider, "merchant_account_id", None)
        if not isinstance(merchant_account_id, str) or not merchant_account_id.strip():
            raise HTTPException(503, "The payment provider merchant account is not configured.")
        if _payment_unavailable(request, provider):
            raise HTTPException(503, "The payment provider is not configured for this environment.")
        if getattr(provider, "merchant_environment", None) == "production":
            # Remember refused requests separately: they have no purchase or Stripe session.
            db.execute("""CREATE TABLE IF NOT EXISTS rejected_live_checkouts (
                merchant TEXT NOT NULL, account TEXT NOT NULL, request_ref TEXT NOT NULL,
                PRIMARY KEY (merchant, account, request_ref)
            )""")
            ref = "key:" + key if key is not None else "quote:" + payload.quote_id
            scope = (merchant_account_id, payload.customer_account_id, ref)
            if _live_sales_state(db, merchant_account_id) != "active":
                if existing is None:
                    db.execute("INSERT OR IGNORE INTO rejected_live_checkouts VALUES (?, ?, ?)", scope)
                # Return normally so the rejection commits under the checkout lock.
                return JSONResponse(status_code=409, content={"detail": {
                    "code": "live_sales_suspended", "message": "New live checkout is suspended.",
                }})
            if db.execute("""SELECT 1 FROM rejected_live_checkouts
                             WHERE merchant=? AND account=? AND request_ref=?""", scope).fetchone():
                raise HTTPException(409, detail={"code": "checkout_previously_rejected",
                                                 "message": "Start a new checkout request."})
        quote = _stored_quote(db, payload.quote_id, payload.customer_account_id)
        now = _quote_now()
        if quote["status"] != "accepted":
            raise HTTPException(409, detail={
                "code": "quote_not_accepted",
                "message": "Accept the purchase quote before starting checkout.",
            })
        if now >= datetime.fromisoformat(quote["expires_at"]):
            raise HTTPException(409, detail={
                "code": "quote_expired",
                "message": "This quote has expired. Request and accept a new quote.",
            })
        if existing is not None:
            if existing["accepted_quote"] != quote or existing["quote_id"] != payload.quote_id:
                raise HTTPException(409, "The original checkout terms do not match.")
            purchase = existing
        else:
            purchase = {
                "purchase_id": str(uuid4()),
                "customer_account_id": payload.customer_account_id,
                "actor_id": context["user_account_id"],
                "quote_id": quote["quote_id"],
                "accepted_quote": quote,
                "merchant_environment": getattr(provider, "merchant_environment", None),
                "merchant_account_id": merchant_account_id,
                "status": "pending",
                "created_at": now.isoformat(),
                "checkout_id": None,
                "checkout_url": None,
            }
            db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)", (
                purchase["purchase_id"], payload.customer_account_id, json.dumps(purchase),
            ))
            if key is not None:
                db.execute("INSERT INTO credit_checkout_requests VALUES (?, ?, ?, ?)", (
                    payload.customer_account_id, key, payload.quote_id, purchase["purchase_id"],
                ))
    # The transaction is committed and the connection closed before external
    # work. The provider receives the stable purchase identity for correlation.
    try:
        checkout = provider.create_checkout(
            purchase_id=purchase["purchase_id"],
            customer_account_id=quote["customer_account_id"],
            quote_id=quote["quote_id"],
            package_id=quote["package_id"],
            quantity=quote["quantity"],
            price_cents=quote["price_cents"],
            currency=quote["currency"],
            catalog_version=quote["catalog_version"],
        )
    except Exception as error:
        # The pending purchase stays recorded for reconciliation. The provider
        # exception is not chained, logged or returned (IS-4R3S1).
        diagnostic_id = _provider_failure(
            "checkout_start", error,
            package_id=quote["package_id"],
            setting=MERCHANT_SETTING if isinstance(error, (MerchantMismatch, MerchantChargesDisabled)) else None,
            purchase_id=purchase["purchase_id"],
            customer_account_id=payload.customer_account_id,
        )
        if existing is not None and isinstance(error, CheckoutBindingError):
            message = "The original checkout could not be verified. Billing review is required."
            _record_checkout_failure(purchase["purchase_id"], payload.customer_account_id,
                                     "checkout_reconciliation_required", message)
            return JSONResponse({
                "detail": message, "purchase_id": purchase["purchase_id"], "diagnostic_id": diagnostic_id,
            }, status_code=409, headers={"Cache-Control": "no-store"})
        return JSONResponse({
            "detail": "The payment provider could not start checkout. Try again later.",
            "purchase_id": purchase["purchase_id"],
            "diagnostic_id": diagnostic_id,
        }, status_code=503, headers={"Cache-Control": "no-store"})
    if not isinstance(checkout, dict):
        raise HTTPException(502, "The payment provider returned an invalid checkout.")
    checkout_id = checkout.get("checkout_id")
    checkout_url = checkout.get("checkout_url")
    if not isinstance(checkout_id, str) or not checkout_id.strip():
        raise HTTPException(502, "The payment provider returned no checkout identity.")
    if not is_approved_checkout_destination(provider, checkout_url):
        _record_checkout_failure(
            purchase["purchase_id"], payload.customer_account_id, "untrusted_checkout_destination",
            "The payment provider returned a destination outside the approved checkout policy.",
        )
        raise HTTPException(502, "The payment provider returned an untrusted checkout destination.")

    with CustomerValidationStore().connection() as db:
        db.execute("BEGIN IMMEDIATE")
        purchase = _stored_purchase(db, purchase["purchase_id"], payload.customer_account_id)
        # Another retry may have linked the session while this call was in flight.
        if purchase["checkout_id"]:
            if purchase["checkout_id"] != checkout_id or purchase["checkout_url"] != checkout_url:
                raise HTTPException(409, "Conflicting checkout session.")
            return _checkout_outcome(purchase)
        if purchase.get("checkout_failure"):
            raise HTTPException(409, "Checkout requires billing review.")
        purchase["checkout_id"] = checkout_id
        purchase["checkout_url"] = checkout_url
        if purchase.get("merchant_environment") is None:
            purchase["merchant_environment"] = checkout.get("merchant_environment")
        db.execute(
            "UPDATE credit_purchases SET document=? WHERE purchase_id=? AND customer_account_id=?",
            (json.dumps(purchase), purchase["purchase_id"], payload.customer_account_id),
        )
    return _checkout_outcome(purchase)


def _reject_payment_notification():
    """Record an untrusted notification without retaining its contents."""
    import logging

    diagnostic_id = uuid4().hex
    logging.getLogger("uad.payments").warning(
        "Payment notification rejected: provider origin unverified; diagnostic_id=%s",
        diagnostic_id,
        extra={
            "event_type": "payment_notification_rejected",
            "reason": "provider_origin_unverified",
            "diagnostic_id": diagnostic_id,
        },
    )
    return JSONResponse({
        "detail": "Payment notification origin could not be verified.",
        "diagnostic_id": diagnostic_id,
    }, status_code=401, headers={"Cache-Control": "no-store"})


def _check_checkout_metadata(payment, purchase):
    quote = purchase["accepted_quote"]
    metadata = payment.pop("metadata")
    if any(metadata.get(k) != str(quote[k])
           for k in ("quote_id", "package_id", "quantity", "catalog_version")):
        raise HTTPException(409, "Checkout terms do not match the recorded quote.")


def _bind_financial_notification(provider, facts):
    """Resolve ownership from one paid purchase, never from provider metadata."""
    with CustomerValidationStore().connection() as db:
        _initialize_purchases(db)
        rows = db.execute("""
            SELECT purchase_id, customer_account_id FROM credit_purchases
            WHERE json_extract(document, '$.status')='paid'
              AND json_extract(document, '$.merchant_environment')=?
              AND json_extract(document, '$.merchant_account_id')=?
              AND json_extract(document, '$.payment_id')=?
            LIMIT 2
        """, (facts["merchant_environment"], facts["merchant_account_id"], facts["payment_id"])).fetchall()
        if len(rows) != 1:
            raise HTTPException(409, "No unique captured purchase.")
        purchase_id, account = rows[0]
        bound = dict(facts, customer_account_id=account, purchase_id=purchase_id)
        if facts["event_type"] == "refund.succeeded":
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='credit_refunds'").fetchone():
                raise HTTPException(409, "No refund hold.")
            keys = db.execute("""
                SELECT request_key FROM credit_refunds WHERE account_id=?
                  AND json_extract(document, '$.purchase_id')=?
                  AND json_extract(document, '$.payment_id')=?
            """, (account, purchase_id, facts["payment_id"]))
            reference = bound.pop("refund_reference")
            matches = [key for key, in keys if provider.refund_reference(facts["payment_id"], key) == reference]
            if len(matches) != 1:
                raise HTTPException(409, "No unique refund request.")
            bound["idempotency_key"] = matches[0]
        return bound


@router.post("/payment-notifications")
async def receive_payment_notification(request: Request):
    """Authenticate the original bytes before any financial-state access.

    The provider adapter must raise ValueError for invalid origin/signature.
    Provider exceptions, headers and payloads are never included in logs.
    Inconsistent captures are durably held for review. Matching captures are
    issued atomically and deduplicated by payment identity.
    """
    provider = _checkout_provider
    if provider is None:
        provider = getattr(request.app.state, "_configured_checkout", None)
    if provider is None and request.headers.get("Stripe-Signature"):
        return _configuration_failure(request, "notification verification")
    signature = request.headers.get(getattr(provider, "notification_header", "Payment-Signature"))
    if not signature or not signature.strip():
        return _reject_payment_notification()
    verifier = getattr(provider, "verify_notification", None)
    if not callable(verifier) or _payment_unavailable(request, provider, notification=True):
        setting = SIGNING_SECRET if not credentials_for(request).get(SIGNING_SECRET, "").strip() else None
        return _configuration_failure(request, "notification verification", setting)
    raw_body = await request.body()
    try:
        payment = verifier(raw_body=raw_body, signature=signature)
    except ValueError:
        return _reject_payment_notification()
    except Exception as error:
        # An adapter outage is not proof of invalid origin. Do not expose an
        # exception that may contain credentials or notify success to callers.
        diagnostic_id = _provider_failure("payment_notification", error)
        return JSONResponse({
            "detail": "Payment notification verification is temporarily unavailable.",
            "diagnostic_id": diagnostic_id,
        }, status_code=503, headers={"Cache-Control": "no-store"})
    if provider is getattr(request.app.state, "_configured_checkout", None):
        if payment.get("event_type") == "payout.unchanged":
            return JSONResponse({"status": "ignored"}, headers={"Cache-Control": "no-store"})
        if payment.get("event_type") in ("payout.reconciliation_completed", "payout.updated", "payout.failed"):
            from starlette.concurrency import run_in_threadpool
            from app.services.merchant_payouts import reconcile_payout

            try:
                status = await run_in_threadpool(
                    reconcile_payout, CustomerValidationStore(), provider, payment
                )
            except ValueError:
                raise HTTPException(409, "Payout evidence cannot be reconciled.") from None
            except Exception as error:
                diagnostic = _provider_failure("payout_reconciliation", error)
                return JSONResponse({"status": "unavailable", "diagnostic_id": diagnostic},
                                    status_code=503, headers={"Cache-Control": "no-store"})
            return JSONResponse({"status": status}, headers={"Cache-Control": "no-store"})
        if payment.get("event_type") in ("refund.succeeded", "dispute.opened", "dispute.resolved"):
            payment = _bind_financial_notification(provider, payment)
        else:
            if provider.merchant_environment == "production":
                return _reconcile_verified_capture(
                    payment, production_merchant=provider.merchant_account_id,
                )
            # Stripe returns our purchase reference. Resolve ownership from the
            # committed checkout, never from a customer-supplied account value.
            with CustomerValidationStore().connection() as db:
                _initialize_purchases(db)
                row = db.execute(
                    "SELECT customer_account_id, document FROM credit_purchases WHERE purchase_id=?",
                    (payment["purchase_id"],),
                ).fetchone()
            if not row:
                raise HTTPException(409, "Unknown checkout purchase.")
            purchase = json.loads(row["document"])
            _check_checkout_metadata(payment, purchase)
            payment["customer_account_id"] = row["customer_account_id"]
            return _reconcile_verified_capture(payment, stripe_verification="signed_capture_verification")
    if isinstance(payment, dict) and payment.get("event_type") in ("dispute.opened", "dispute.resolved"):
        from app.services.validation_credits import apply_verified_dispute

        if any(payment.get(k) != getattr(provider, k, None)
               for k in ("merchant_environment", "merchant_account_id")):
            raise HTTPException(409, "Dispute merchant mismatch.")
        try:
            status = apply_verified_dispute(CustomerValidationStore(), payment)
        except ValueError:
            raise HTTPException(409, "Dispute evidence cannot be reconciled.") from None
        return JSONResponse({"status": status}, headers={"Cache-Control": "no-store"})
    if isinstance(payment, dict) and payment.get("event_type") == "refund.succeeded":
        from app.services.validation_credits import complete_verified_refund

        if any(payment.get(k) != getattr(provider, k, None)
               for k in ("merchant_environment", "merchant_account_id")):
            raise HTTPException(409, "Refund merchant mismatch.")
        try:
            complete_verified_refund(CustomerValidationStore(), payment)
        except ValueError:
            raise HTTPException(409, "Refund evidence cannot be reconciled.") from None
        return JSONResponse({"status": "completed"}, headers={"Cache-Control": "no-store"})
    return _reconcile_verified_capture(payment)


class CreditRefundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_account_id: str = Field(min_length=1)
    purchase_id: str = Field(min_length=1)
    lot_id: str = Field(min_length=1)
    quantity: int = Field(strict=True, gt=0)


@router.post("/credit-refunds")
def start_credit_refund(request: Request, payload: CreditRefundRequest):
    from app.adapters.stripe_checkout import RefundDispatchUnconfirmed
    from app.services.validation_credits import request_credit_refund

    context, _ = _billing_account(request, payload.customer_account_id)
    require_same_origin_payment_request(request)
    key = request.headers.get("Idempotency-Key")
    if not key or not key.strip() or len(key) > 255:
        raise HTTPException(400, "Idempotency-Key must contain 1 to 255 characters.")
    provider = getattr(request.app.state, "_configured_checkout", None)
    if not callable(getattr(provider, "request_refund", None)) or _payment_unavailable(request, provider):
        raise HTTPException(503, "The refund provider is unavailable.")
    headers = {"Cache-Control": "no-store"}
    try:
        refund = request_credit_refund(
            store=CustomerValidationStore(), actor_id=context["user_account_id"],
            idempotency_key=key, provider=provider, **payload.model_dump(),
        )
    except PermissionError:
        raise HTTPException(403, "Billing administrator access required.") from None
    except ValueError:
        raise HTTPException(409, "Refund request conflicts with the purchase or an existing request.") from None
    except RefundDispatchUnconfirmed:
        return JSONResponse({"status": "unresolved"}, status_code=503, headers=headers)
    return JSONResponse({"status": refund["status"]}, headers=headers,
                        status_code=202 if refund["status"] in ("held", "pending_review") else 200)


@router.get("/credit-refunds/{request_key}/confirmation")
def refund_confirmation(request: Request, request_key: str, customer_account_id: str):
    from app.services.validation_credits import read_refund

    _billing_account(request, customer_account_id)
    with CustomerValidationStore().connection() as db:
        refund = read_refund(db, customer_account_id, request_key)
    if not refund:
        raise HTTPException(404, "Refund not found.")
    if refund["status"] != "completed":
        if refund["status"] == "failed":
            raise HTTPException(409, "Refund failed and the credit hold was released.")
        raise HTTPException(409, "Refund confirmation is pending.")
    fields = ("status", "refund_id", "purchase_id", "quantity", "amount_cents",
              "currency", "completed_at")
    return JSONResponse({k: refund[k] for k in fields}, headers={"Cache-Control": "no-store"})


def _unimplemented_verified_payment():
    return JSONResponse({
        "detail": "Verified payment notification processing is not implemented.",
    }, status_code=501, headers={"Cache-Control": "no-store"})

def _reconcile_verified_capture(payment, *, settlement=None, stripe_verification=None,
                                production_merchant=None):
    """Retain inconsistent verified financial facts without paying a purchase.

    The adapter returns normalized facts, not raw payloads or secrets.
    Checkout correlation is independent of the claimed purchase reference.
    Only a committed review record permits a hold acknowledgement.
    """
    import hashlib

    fields = (
        "event_id", "payment_id", "status", "purchase_id",
        "customer_account_id", "checkout_id", "amount_cents", "currency",
        "merchant_environment", "merchant_account_id",
    )
    if production_merchant is not None:
        # Never trust a customer identity from a mismatched production event.
        fields = tuple(name for name in fields if name != "customer_account_id")
    if (
        not isinstance(payment, dict)
        or any(not isinstance(payment.get(name), str) or not payment[name].strip()
               for name in fields if name != "amount_cents")
        or type(payment.get("amount_cents")) is not int
        or payment["amount_cents"] < 0
    ):
        return JSONResponse({
            "detail": "The verified provider event has invalid normalized payment facts.",
        }, status_code=503, headers={"Cache-Control": "no-store"})
    if payment["status"] not in {"captured", "pending", "declined", "canceled", "authorized"}:
        return _unimplemented_verified_payment()

    # Persist only explicit financial fields; never headers, signatures, card
    # data, raw payloads, or incidental fields returned by the adapter.
    facts = {name: payment[name] for name in fields}
    fingerprint = hashlib.sha256(
        json.dumps(facts, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    with CustomerValidationStore().connection() as db:
        _initialize_purchases(db)
        db.execute("""CREATE TABLE IF NOT EXISTS payment_reconciliation_cases (
            reconciliation_id TEXT PRIMARY KEY,
            fingerprint TEXT NOT NULL UNIQUE,
            document TEXT NOT NULL
        )""")
        db.execute("BEGIN IMMEDIATE")
        purchases = [
            json.loads(row["document"])
            for row in db.execute("SELECT document FROM credit_purchases").fetchall()
        ]
        matches = [
            purchase for purchase in purchases
            if purchase.get("checkout_id") == facts["checkout_id"]
        ]
        discrepancies = []
        purchase = matches[0] if len(matches) == 1 else None
        if purchase is None:
            # Unknown or ambiguous checkout identity never authorizes credit
            # or makes a claimed purchase/account trustworthy.
            discrepancies.append({
                "field": "checkout_id",
                "expected": "one recorded purchase checkout",
                "actual": facts["checkout_id"],
            })
        else:
            quote = purchase["accepted_quote"]
            expected = {
                "amount_cents": quote["price_cents"],
                "currency": quote["currency"],
                "purchase_id": purchase["purchase_id"],
                "merchant_environment": purchase.get("merchant_environment"),
                "merchant_account_id": purchase.get("merchant_account_id"),
                "customer_account_id": purchase["customer_account_id"],
            }
            if production_merchant is not None:
                del expected["customer_account_id"]
            discrepancies = [
                {"field": field, "expected": value, "actual": facts[field]}
                for field, value in expected.items()
                if facts[field] != value
            ]
        if production_merchant is not None:
            # Check the endpoint binding even if the checkout ID is unknown.
            for field, configured in (("merchant_environment", "production"),
                                      ("merchant_account_id", production_merchant)):
                if facts[field] != configured and not any(d["field"] == field for d in discrepancies):
                    discrepancies.append({"field": field, "expected": configured, "actual": facts[field]})
            if not discrepancies:
                # Validate the signed package terms before the shared, atomic
                # issuance path credits the owner of the stored purchase.
                _check_checkout_metadata(payment, purchase)
        if not discrepancies:
            _initialize_payment_issuances(db)
            issued = db.execute(
                "SELECT purchase_id FROM payment_credit_issuances "
                "WHERE merchant_environment=? AND payment_id=?",
                (facts["merchant_environment"], facts["payment_id"]),
            ).fetchone()
            prior = db.execute(
                "SELECT payment_id FROM payment_credit_issuances WHERE purchase_id=?",
                (purchase["purchase_id"],),
            ).fetchone()
            if issued is not None and issued["purchase_id"] != purchase["purchase_id"]:
                discrepancies.append({
                    "field": "purchase_id", "expected": issued["purchase_id"],
                    "actual": facts["purchase_id"],
                })
            elif prior is not None and prior["payment_id"] != facts["payment_id"]:
                discrepancies.append({
                    "field": "payment_id", "expected": prior["payment_id"],
                    "actual": facts["payment_id"],
                })
            elif issued is not None:
                # Late fee evidence can enrich a paid purchase, never reissue its credits.
                if settlement is not None:
                    previous = purchase.get("merchant_settlement")
                    if previous is None:
                        purchase["merchant_settlement"] = settlement
                        db.execute("UPDATE credit_purchases SET document=? WHERE purchase_id=?",
                                   (json.dumps(purchase), purchase["purchase_id"]))
                    elif previous != settlement:
                        raise HTTPException(409, "Conflicting merchant settlement evidence.")
                return JSONResponse({
                    "status": "paid", "purchase_id": purchase["purchase_id"],
                    "payment_id": facts["payment_id"],
                }, headers={"Cache-Control": "no-store"})
            elif facts["status"] != "captured":
                # A verified noncapture changes purchase state only. The
                # issuance check above prevents any downgrade of a paid purchase.
                purchase["status"] = facts["status"]
                purchase["payment_id"] = facts["payment_id"]
                db.execute("UPDATE credit_purchases SET document=? WHERE purchase_id=?", (
                    json.dumps(purchase), purchase["purchase_id"],
                ))
                return JSONResponse({
                    "status": purchase["status"], "purchase_id": purchase["purchase_id"],
                }, headers={"Cache-Control": "no-store"})
            elif purchase["status"] not in {"pending", "authorized", "declined", "canceled"}:
                discrepancies.append({
                    "field": "purchase_status", "expected": "pending",
                    "actual": purchase["status"],
                })
            else:
                if settlement is not None:
                    purchase["merchant_settlement"] = settlement
                return _issue_captured_payment(db, purchase, facts, stripe_verification=stripe_verification)

        existing = db.execute(
            "SELECT document FROM payment_reconciliation_cases WHERE fingerprint=?",
            (fingerprint,),
        ).fetchone()
        if existing is not None:
            case = json.loads(existing["document"])
        else:
            case = {
                "reconciliation_id": str(uuid4()),
                "status": "held_for_reconciliation",
                "event_id": facts["event_id"],
                "payment_id": facts["payment_id"],
                "checkout_id": facts["checkout_id"],
                "recorded_purchase_id": purchase["purchase_id"] if purchase else None,
                "reported_purchase_id": facts["purchase_id"],
                "verified_payment": facts,
                "discrepancies": discrepancies,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
            }
            db.execute(
                "INSERT INTO payment_reconciliation_cases "
                "(reconciliation_id, fingerprint, document) VALUES (?, ?, ?)",
                (case["reconciliation_id"], fingerprint, json.dumps(case)),
            )
    return JSONResponse({
        "status": case["status"],
        "reconciliation_id": case["reconciliation_id"],
    }, status_code=202, headers={"Cache-Control": "no-store"})

def _initialize_payment_issuances(db):
    # Durable constraints, not notification IDs or process-local locks.
    # Use the caller's BEGIN IMMEDIATE transaction; never executescript here.
    db.execute("""CREATE TABLE IF NOT EXISTS payment_credit_issuances (
        merchant_environment TEXT NOT NULL,
        payment_id TEXT NOT NULL,
        purchase_id TEXT NOT NULL UNIQUE REFERENCES credit_purchases(purchase_id),
        lot_id TEXT NOT NULL UNIQUE,
        PRIMARY KEY (merchant_environment, payment_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS cv_credit_lots (
        lot_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
        payment_id TEXT NOT NULL,
        remaining INTEGER NOT NULL CHECK (remaining >= 0)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS cv_credit_history (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        document TEXT NOT NULL
    )""")


def _issue_captured_payment(db, purchase, facts, *, stripe_verification=None):
    """Claim payment, issue credits and confirm purchase in one transaction.

    The outer connection commits before returning the HTTP response. Any
    failure rolls back the claim, lot, history and purchase together.
    """
    quote = purchase["accepted_quote"]
    lot_id = str(uuid4())
    confirmed_at = datetime.now(timezone.utc).isoformat()
    db.execute("INSERT INTO payment_credit_issuances VALUES (?, ?, ?, ?)", (
        facts["merchant_environment"], facts["payment_id"], purchase["purchase_id"], lot_id,
    ))
    db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)", (
        lot_id, purchase["customer_account_id"], facts["payment_id"], quote["quantity"],
    ))
    db.execute("INSERT INTO cv_credit_history(document) VALUES (?)", (json.dumps({
        "kind": "purchased_credits_issued",
        "purchase_id": purchase["purchase_id"],
        "payment_id": facts["payment_id"],
        "merchant_environment": facts["merchant_environment"],
        "customer_account_id": purchase["customer_account_id"],
        "lot_id": lot_id,
        "quantity": quote["quantity"],
        "catalog_version": quote["catalog_version"],
        "effective_at": confirmed_at,
    }),))
    purchase["status"] = "paid"
    purchase["payment_id"] = facts["payment_id"]
    purchase["confirmed_at"] = confirmed_at
    # Only the configured adapter paths supply the verification method. Record
    # the first successful issuance in the same transaction as its credit lot.
    if stripe_verification and facts["merchant_environment"] == "sandbox":
        purchase["readiness_evidence"] = {
            "provider": "stripe",
            "environment": "sandbox",
            "checkout_id": facts["checkout_id"],
            "payment_id": facts["payment_id"],
            "event_id": facts["event_id"],
            "recorded_at": confirmed_at,
            "exercised_behaviors": ["hosted_checkout", stripe_verification, "credit_issuance"],
            "production_capture_verified": False,
            "bank_receipt_verified": False,
            "production_ready": False,
        }
    db.execute("UPDATE credit_purchases SET document=? WHERE purchase_id=?", (
        json.dumps(purchase), purchase["purchase_id"],
    ))
    return JSONResponse({
        "status": "paid", "purchase_id": purchase["purchase_id"],
        "payment_id": facts["payment_id"],
    }, headers={"Cache-Control": "no-store"})

@router.get("/credit-purchases/{purchase_id}/receipt", response_class=HTMLResponse)
def credit_purchase_receipt(request: Request, purchase_id: str, customer_account_id: str):
    """Render a confirmed purchase receipt without changing financial state."""
    _billing_account(request, customer_account_id)
    with CustomerValidationStore().connection() as db:
        _initialize_purchases(db)
        purchase = _stored_purchase(db, purchase_id, customer_account_id)
        if purchase["status"] != "paid":
            raise HTTPException(409, "A payment receipt is available after confirmed capture.")
        # Capture and issuance commit together. Read the current balance, not
        # the package quantity or a balance cached at the time of purchase.
        from app.services.account_cycle_validation import account_credit_balance
        balance = account_credit_balance(db, customer_account_id).available
    quote = purchase["accepted_quote"]
    cents = quote["price_cents"]
    amount = f"{cents // 100}.{cents % 100:02d}"
    # One receipt per immutable purchase identity, stable across page reloads
    # and existing paid purchases; reading never creates a new financial row.
    receipt_id = "receipt-" + purchase["purchase_id"]
    rows = [
        ("Receipt number", "receipt-id", receipt_id),
        ("Purchase", "receipt-purchase-id", purchase["purchase_id"]),
        ("Payment", "receipt-payment-id", purchase["payment_id"]),
        ("Customer account", "receipt-account-id", purchase["customer_account_id"]),
        ("Credits purchased", "receipt-credit-quantity", quote["quantity"]),
        ("Amount paid", "receipt-amount-paid", amount),
        ("Currency", "receipt-currency", quote["currency"]),
        ("Catalog version", "receipt-catalog-version", quote["catalog_version"]),
        ("Payment confirmed", "receipt-confirmed-at", purchase["confirmed_at"]),
    ]
    details = "".join(
        f'<dt>{escape(label)}</dt><dd data-testid="{test_id}">{escape(str(value))}</dd>'
        for label, test_id, value in rows
    )
    return HTMLResponse(f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Payment receipt â€” UAD 3.6</title>
<style>
body {{ font: 1rem/1.5 system-ui, sans-serif; color: #202a35; margin: 2rem; }}
main {{ max-width: 48rem; margin: auto; }}
dt {{ font-weight: bold; margin-top: 1rem; }}
dd {{ margin-left: 0; overflow-wrap: anywhere; }}
.balance {{ padding: 1rem; background: #eef4fa; }}
</style>
</head>
<body><main>
<h1>Payment receipt</h1>
<p>Your payment is confirmed and your purchased credits have been issued.</p>
<dl>{details}</dl>
<h2>Current credit balance</h2>
<p class="balance">Available validation credits:
<strong data-testid="available-credit-balance">{balance}</strong></p>
<p>This balance reflects available credits when this page was loaded.</p>
</main></body></html>""",
        headers={"Cache-Control": "no-store", "Vary": "Cookie"},
    )

@router.get("/credit-purchases/{purchase_id}/status", response_class=HTMLResponse)
def credit_purchase_status(request: Request, purchase_id: str, customer_account_id: str):
    """Show durable purchase state and live available credits to its account."""
    from app.services.account_cycle_validation import CycleStore

    _billing_account(request, customer_account_id)
    with CustomerValidationStore().connection() as db:
        _initialize_purchases(db)
        purchase = _stored_purchase(db, purchase_id, customer_account_id)
    balance = CycleStore().available_credits(customer_account_id)
    labels = {
        "pending": "Payment pending",
        "declined": "Payment declined",
        "canceled": "Payment canceled",
        "authorized": "Authorized but uncaptured",
        "paid": "Payment confirmed",
    }
    status = purchase["status"]
    label = labels.get(status, "Payment state requires review")
    message = (
        "Purchased credits have been issued for this purchase."
        if status == "paid"
        else "No purchased credits have been issued for this purchase."
    )
    receipt_link = ""
    if status == "paid":
        from urllib.parse import quote as urlquote
        destination = (
            "/credit-purchases/" + urlquote(purchase["purchase_id"], safe="")
            + "/receipt?" + urlencode({"customer_account_id": customer_account_id})
        )
        receipt_link = f'<p><a href="{escape(destination, quote=True)}">View payment receipt</a></p>'
    return HTMLResponse(f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Purchase status â€” UAD 3.6</title>
<style>
body {{ font: 1rem/1.5 system-ui, sans-serif; color: #202a35; margin: 2rem; }}
main {{ max-width: 48rem; margin: auto; }}
dt {{ font-weight: bold; margin-top: 1rem; }}
dd {{ margin-left: 0; overflow-wrap: anywhere; }}
</style>
</head>
<body><main>
<h1>Purchase status</h1>
<h2 data-testid="purchase-status">{escape(label)}</h2>
<dl>
<dt>Purchase</dt><dd data-testid="purchase-id">{escape(purchase["purchase_id"])}</dd>
<dt>Customer account</dt><dd data-testid="purchase-account-id">{escape(customer_account_id)}</dd>
</dl>
<p data-testid="purchase-credit-message">{escape(message)}</p>
<p>Available validation credits:
<strong data-testid="available-credit-balance">{balance}</strong></p>
<p>This balance reflects available credits when this page was loaded.</p>
{receipt_link}
</main></body></html>""",
        headers={"Cache-Control": "no-store", "Vary": "Cookie"},
    )

class PurchaseReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_account_id: str = Field(min_length=1)


@router.post("/credit-purchases/{purchase_id}/reconcile")
def reconcile_credit_purchase(
    request: Request, purchase_id: str, payload: PurchaseReconciliationRequest,
):
    """Recover a provider outcome without relying on a browser or webhook.

    Provider verification runs outside the database transaction. The existing
    payment processor then re-reads durable state under its write lock and
    enforces payment/purchase uniqueness, including across process restarts.
    """
    _billing_account(request, payload.customer_account_id)
    require_same_origin_payment_request(request)
    with CustomerValidationStore().connection() as db:
        _initialize_purchases(db)
        purchase = _stored_purchase(db, purchase_id, payload.customer_account_id)
    checkout_id = purchase.get("checkout_id")
    if not checkout_id:
        raise HTTPException(409, "The purchase has no recorded checkout to reconcile.")
    provider = _checkout_provider
    if provider is None:
        provider = getattr(request.app.state, "_configured_checkout", None)
    if provider is None:
        return _configuration_failure(request, "purchase verification")
    verifier = getattr(provider, "verify_payment", None)
    if not callable(verifier) or _payment_unavailable(request, provider):
        raise HTTPException(503, "Provider payment reconciliation is not configured.")
    try:
        payment = verifier(checkout_id=checkout_id)
    except Exception as error:
        # Provider exceptions may contain credentials; expose no raw details.
        diagnostic_id = _provider_failure(
            "reconciliation", error,
            purchase_id=purchase_id,
            customer_account_id=payload.customer_account_id,
            checkout_id=checkout_id,
        )
        return JSONResponse({
            "detail": "Provider payment verification is temporarily unavailable.",
            "diagnostic_id": diagnostic_id,
        }, status_code=503, headers={"Cache-Control": "no-store"})
    # A query must never redirect reconciliation to an unrelated checkout.
    # Other mismatches are retained by the common financial-review processor.
    if not isinstance(payment, dict) or payment.get("checkout_id") != checkout_id:
        raise HTTPException(502, "Provider verification did not identify the requested checkout.")
    if provider is getattr(request.app.state, "_configured_checkout", None):
        if payment["status"] in ("pending", "canceled"):
            return JSONResponse({"status": payment["status"]}, headers={"Cache-Control": "no-store"})
        _check_checkout_metadata(payment, purchase)
        payment["customer_account_id"] = purchase["customer_account_id"]
        return _reconcile_verified_capture(
            payment, settlement=payment.get("merchant_settlement"),
            stripe_verification="checkout_lookup_verification",
        )
    return _reconcile_verified_capture(payment)


@router.post("/credit-refunds/{request_key}/reconcile")
def reconcile_credit_refund(
    request: Request, request_key: str, payload: PurchaseReconciliationRequest,
):
    """Look up a committed hold without issuing another refund."""
    from app.services.validation_credits import reconcile_verified_refund, read_refund

    account = payload.customer_account_id
    _billing_account(request, account)
    require_same_origin_payment_request(request)
    store = CustomerValidationStore()
    with store.connection() as db:
        refund = read_refund(db, account, request_key)
    if not refund:
        raise HTTPException(404, "Refund not found.")
    headers = {"Cache-Control": "no-store"}
    if refund["status"] in ("completed", "failed"):
        return JSONResponse({"status": refund["status"]}, headers=headers)
    if refund["status"] != "held":
        raise HTTPException(409, "Refund is not held for reconciliation.")

    provider = _checkout_provider
    configured = provider is None
    if configured:
        provider = getattr(request.app.state, "_configured_checkout", None)
    verify = getattr(provider, "verify_refund", None)
    if (not callable(verify) or _payment_unavailable(request, provider)
            or refund.get("merchant_environment") != provider.merchant_environment
            or refund.get("merchant_account_id") != provider.merchant_account_id):
        return JSONResponse({"status": "unresolved"}, status_code=503, headers=headers)

    # A lost dispatch response may leave us without a provider refund ID.
    # Query by the original payment and key, outside the write transaction.
    try:
        lookup = dict(payment_id=refund["payment_id"], idempotency_key=request_key)
        if configured:
            lookup["hold"] = refund
        facts = verify(**lookup)
    except Exception as error:
        diagnostic = _provider_failure("verify_refund", error, customer_account_id=account)
        return JSONResponse({"status": "unresolved", "diagnostic_id": diagnostic},
                            status_code=503, headers=headers)
    if not isinstance(facts, dict) or facts.get("status") not in ("succeeded", "failed"):
        return JSONResponse({"status": "unresolved"}, status_code=202, headers=headers)
    # Prevent a lookup from settling a different valid hold.
    if facts.get("customer_account_id") != account or facts.get("idempotency_key") != request_key:
        raise HTTPException(502, "Provider returned a different refund request.")
    try:
        outcome = reconcile_verified_refund(store, facts)
    except ValueError:
        raise HTTPException(409, "Refund evidence cannot be reconciled.") from None
    return JSONResponse({"status": outcome}, headers=headers,
                        status_code=202 if outcome == "unresolved" else 200)

# Short-lived, signed completion notice, not an authentication credential.
# A process restart invalidates it; direct visits remain neutral.
import hashlib as _logout_hashlib
import hmac as _logout_hmac
import secrets as _logout_secrets
import time as _logout_time

_LOGOUT_NOTICE_KEY = _logout_secrets.token_bytes(32)


def _logout_notice():
    timestamp = str(int(_logout_time.time()))
    signature = _logout_hmac.new(
        _LOGOUT_NOTICE_KEY, timestamp.encode("ascii"), _logout_hashlib.sha256,
    ).hexdigest()
    return timestamp + "." + signature


def _valid_logout_notice(value):
    try:
        timestamp, signature = value.split(".", 1)
        age = _logout_time.time() - int(timestamp)
        expected = _logout_hmac.new(
            _LOGOUT_NOTICE_KEY, timestamp.encode("ascii"), _logout_hashlib.sha256,
        ).hexdigest()
        return 0 <= age <= 300 and _logout_hmac.compare_digest(signature, expected)
    except (ValueError, UnicodeError):
        return False


def session_cookie_path(request: Request) -> str:
    base = request.scope.get("root_path", "").rstrip("/")
    return base if base in ("/uad", "/uad-qa") else "/"


def session_ended(request: Request, authentication, *, revoke=False) -> bool:
    """Block local replay even while a sealed WorkOS session can validate offline."""
    base = session_cookie_path(request)
    if base == "/":
        return False
    session_id = getattr(authentication, "session_id", None)
    if not isinstance(session_id, str) or not session_id:
        if revoke:
            raise ValueError("Missing hosted session identity")
        return True
    client = credentials_for(request)["WORKOS_CLIENT_ID"]
    digest = hashlib.sha256(session_id.encode()).hexdigest()
    key = (base, client, digest)
    with CustomerValidationStore().connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS ended_hosted_sessions (
            base TEXT NOT NULL, client TEXT NOT NULL, digest TEXT NOT NULL,
            PRIMARY KEY (base, client, digest))""")
        if revoke:
            db.execute("INSERT OR IGNORE INTO ended_hosted_sessions VALUES (?, ?, ?)", key)
            return True
        return db.execute("""SELECT 1 FROM ended_hosted_sessions
                             WHERE base=? AND client=? AND digest=?""", key).fetchone() is not None


@router.post("/logout")
def sign_out(request: Request):
    """Require a same-origin POST, then end the local and hosted session."""
    from urllib.parse import urlsplit
    from app import main

    def origin(value):
        try:
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return None
            if parsed.username or parsed.password:
                return None
            return (parsed.scheme, parsed.hostname.lower(),
                    parsed.port or (443 if parsed.scheme == "https" else 80))
        except ValueError:
            return None

    expected_origin = origin(str(request.base_url))
    supplied_origin = request.headers.get("origin")
    # Do not fall back to Referer when an explicitly untrusted Origin exists.
    source = supplied_origin if supplied_origin is not None else request.headers.get("referer", "")
    if expected_origin is None or origin(source) != expected_origin:
        raise HTTPException(403, "Sign-out requires a same-origin request.")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Cross-site sign-out is not permitted.")

    destination = request.scope.get("root_path", "").rstrip("/") + "/signed-out"
    completed = False
    sealed = request.cookies.get(main.session_cookie_name(session_cookie_path(request)))
    if sealed:
        required = ("WORKOS_API_KEY", "WORKOS_CLIENT_ID", "WORKOS_COOKIE_PASSWORD")
        if any(not credentials_for(request).get(name, "").strip() for name in required):
            raise HTTPException(503, "Hosted sign-out is not configured.")
        try:
            workos = main.WorkOSClient(
                api_key=credentials_for(request)["WORKOS_API_KEY"],
                client_id=credentials_for(request)["WORKOS_CLIENT_ID"],
            )
            session = workos.user_management.load_sealed_session(
                session_data=sealed, cookie_password=credentials_for(request)["WORKOS_COOKIE_PASSWORD"],
            )
            authentication = session.authenticate()
            if authentication.authenticated:
                # The destination is application-owned, never supplied by the
                # browser. WorkOS must permit this URI in its configuration.
                destination = workos.user_management.get_logout_url(
                    session_id=authentication.session_id,
                    return_to=str(request.url.replace(path=destination, query="")),
                )
                session_ended(request, authentication, revoke=True)
                completed = True
            # An invalid local session is cleared without asserting provider
            # revocation or requiring another sign-in.
        except Exception:
            # Preserve the session on an indeterminate provider failure.
            # Never include tokens, cookies or provider error details.
            raise HTTPException(503, "Hosted sign-out is temporarily unavailable.") from None

    response = RedirectResponse(destination, status_code=303,
                                headers={"Cache-Control": "no-store"})
    response.delete_cookie(main.session_cookie_name(session_cookie_path(request)), path=session_cookie_path(request))
    response.delete_cookie("uad_logout_notice", path=session_cookie_path(request))
    if completed:
        response.set_cookie(
            "uad_logout_notice", _logout_notice(), max_age=300,
            httponly=True, secure=request.url.scheme == "https",
            samesite="lax", path=session_cookie_path(request),
        )
    return response
