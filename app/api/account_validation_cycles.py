"""Authenticated HTTP boundary for durable report-validation cycles."""

from functools import partial
from hashlib import sha256
from hmac import compare_digest
from html import escape
import json
import os
import sqlite3
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from app.services.account_cycle_validation import (
    ROOT,
    CycleStore,
    RunnerScopeDenied,
    UndeliveredValidation,
    submit_new_cycle,
)
from app.services.pending_submissions import PendingSubmission
from app.services.validation import validation_service


router = APIRouter()
_QA_RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
_QA_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"}


class NewCycleRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    customer_account_id: str
    package_name: str
    xml_text: str
    entitlement_id: str | None = None
    clarifies_request_key: str | None = None
    roster_membership_id: str | None = None


def _authorized(request, account_id):
    # The entry module includes this router during its own initialization.
    from app.api.customer_validation_entry import _account_context, _selected_account

    context = _account_context(request)
    _selected_account(context, account_id)
    return context


@router.post("/pending-submissions/{pending_id}/resume", status_code=201)
async def resume_pending(request: Request, pending_id: str, customer_account_id: str):
    from contextlib import nullcontext
    from uuid import UUID
    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api.customer_validation_entry import linked_account_context, _selected_account

    actor = _authorized(request, customer_account_id)["user_account_id"]
    origin = request.headers.get("origin")
    if ((origin is not None and origin != str(request.base_url).rstrip("/"))
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"):
        raise HTTPException(403, "Same-origin requests only.")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "JSON required.")
    try:
        if str(UUID(pending_id)) != pending_id:
            raise ValueError
        body = await request.json()
    except ValueError:
        raise HTTPException(422, "Invalid resumption request.") from None
    if body != {"customer_account_id": customer_account_id}:
        raise HTTPException(403, "Only the authorized account may be supplied.")
    key = request.headers.get("Idempotency-Key", "")
    if not key.strip() or len(key) > 256:
        raise HTTPException(422, "Provide a resumption request key.")
    state = request.app.state
    if Path(state.configuration_file).resolve() != (ROOT / "config/configuration.ttl").resolve():
        raise HTTPException(503, "The governed configuration is required.")

    def reauthorize(db):
        # Use the same permissions and transaction as cycle acceptance.
        class AccountView(CustomerValidationStore):
            def connection(self):
                return nullcontext(db)

        user = db.execute("SELECT * FROM entry_users WHERE user_account_id=?", (actor,)).fetchone()
        if user is None:
            raise HTTPException(403, "Current validation permission is required.")
        _selected_account(linked_account_context(AccountView(), dict(user)), customer_account_id)

    try:
        cycle_id = await run_in_threadpool(
            submit_new_cycle, account_id=customer_account_id, actor_id=actor,
            request_key=key, package_name=None, content=None, resume_id=pending_id,
            reauthorize=reauthorize, pending_policy=getattr(state, "pending_submission_policy", None),
            pending_key=getattr(state, "pending_submission_key", None),
        )
    except HTTPException:
        raise
    except PermissionError:
        raise HTTPException(402, "A validation credit is required. No validation started.") from None
    except ValueError:
        raise HTTPException(409, "Cannot resume this request. Check cycle history. "
                            "An expired report requires a new upload.") from None
    except Exception:
        raise HTTPException(503, "Check cycle history and credit balance before retrying.") from None
    return JSONResponse(
        status_code=201, headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
        content={"customer_account_id": customer_account_id, "validation_cycle_id": cycle_id},
    )


@router.post("/validation-cycles", status_code=201)
async def create_account_cycle(request: Request, customer_account_id: str):
    return await _submit_report(request, customer_account_id)


@router.post("/validation-cycles/{validation_cycle_id}/resubmit", status_code=201)
async def resubmit_account_cycle(request: Request, customer_account_id: str, validation_cycle_id: str):
    return await _submit_report(request, customer_account_id, validation_cycle_id)


async def _submit_report(request, customer_account_id, target_cycle_id=None):
    # Authenticate before parsing client identities or protected report data.
    token_digest = _qa_runner_bearer_digest(request, _QA_HEADERS)
    reauthorize = None
    if token_digest is None:
        context = _authorized(request, customer_account_id)
    else:
        def reauthorize(db):
            _authorize_qa_runner_grant(
                db, customer_account_id, token_digest, _QA_HEADERS,
                permission="submit_validation", denied_status=401,
            )

        try:
            with CycleStore().store.connection() as db:
                reauthorize(db)
        except sqlite3.Error:
            raise HTTPException(503, "Service authorization unavailable.", headers=_QA_HEADERS) from None
        context = {
            "user_account_id": _QA_RUNNER, "actor_type": "service",
            "service_identity": _QA_RUNNER,
        }
    # This is the trusted output of authentication, not the HTTP payload.
    # Existing human account contexts have no actor_type field.
    actor_type = context.get("actor_type", "human")
    principal = {}
    if actor_type == "service":
        identity = context.get("service_identity")
        if not isinstance(identity, str) or identity != context["user_account_id"]:
            raise HTTPException(403, "Invalid authenticated service identity.")
        principal["service_identity"] = identity
    elif actor_type != "human":
        raise HTTPException(403, "Invalid authenticated principal type.")
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(
            403, "A same-origin account request is required."
        )

    try:
        payload = NewCycleRequest.model_validate(await request.json())
    except ValueError:
        raise HTTPException(
            422, "Provide customer_account_id, package_name, and xml_text."
        )

    if payload.customer_account_id != customer_account_id:
        raise HTTPException(
            403, "The submitted account must match the authorized account."
        )
    if not payload.xml_text.strip() or not payload.package_name.strip():
        raise HTTPException(422, "A named, nonempty XML report is required.")
    if len(payload.xml_text.encode("utf-8")) > 25 * 1024 * 1024:
        raise HTTPException(413, "The XML report exceeds 25 MiB.")
    if Path(request.app.state.configuration_file).resolve() != (
        ROOT / "config/configuration.ttl"
    ).resolve():
        raise HTTPException(
            503,
            "This engine currently supports only its governed "
            "default configuration.",
        )

    if actor_type == "service" and any(value is not None for value in (
        payload.entitlement_id, payload.clarifies_request_key, payload.roster_membership_id,
    )):
        raise HTTPException(403, "Service access cannot select another billing context.")
    if target_cycle_id is not None and any(value is not None for value in (
        payload.entitlement_id, payload.clarifies_request_key, payload.roster_membership_id,
    )):
        raise HTTPException(409, "A correction must use the existing cycle's allowance and sponsor.")
    membership_id = payload.roster_membership_id
    if membership_id is not None:
        store = CycleStore().store
        with store.connection() as db:
            if not store.active_membership_for_validation(db, membership_id, customer_account_id):
                raise HTTPException(403, "An active roster membership is required.")

    retention = {}
    if actor_type == "human" and membership_id is None and payload.entitlement_id is None:
        policy = getattr(request.app.state, "pending_submission_policy", None)
        if isinstance(policy, dict) and policy.get("enabled") is True:
            retention = {
                "pending_policy": policy.copy(),
                "pending_key": getattr(request.app.state, "pending_submission_key", None),
            }

    try:
        cycle_id = await run_in_threadpool(
            partial(
                submit_new_cycle,
                **retention,
                **principal,
                **({"reauthorize": reauthorize} if reauthorize is not None else {}),
                account_id=customer_account_id,
                entitlement_id=payload.entitlement_id,
                **({"target_cycle_id": target_cycle_id} if target_cycle_id is not None else {}),
                **({"roster_membership_id": membership_id} if membership_id is not None else {}),
                clarifies_request_key=payload.clarifies_request_key,
                actor_id=context["user_account_id"],
                package_name=payload.package_name,
                content=payload.xml_text.encode("utf-8"),
                request_key=(
                    request.headers.get("Idempotency-Key") or uuid4().hex
                ),
            )
        )
        if isinstance(cycle_id, PendingSubmission):
            # Import locally because the entry module includes this router.
            from app.api.customer_validation_entry import _can_purchase_credits, _selected_account

            account = _selected_account(context, customer_account_id)
            content = {
                "status": "pending",
                "pending_submission_id": cycle_id.submission_id,
                "retention_deadline": cycle_id.deadline,
                "detail": (
                    "Your account needs a validation credit. Paid validation has not started. "
                    "Your report is saved pending explicit resumption."
                ),
            }
            # IT-81R2S1: only the account travels to the catalog. The catalog
            # and subsequent payment operations enforce their own authorization.
            if _can_purchase_credits(context, account, customer_account_id):
                query = urlencode({"customer_account_id": customer_account_id})
                content["purchase_url"] = f"/credit-packages?{query}"
            else:
                content["detail"] += (
                    " Ask an authorized billing administrator to purchase credits for this account. "
                    "Once credits are available, resume your report before the retention deadline."
                )
            return JSONResponse(
                status_code=402,
                headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
                content=content,
            )
    except HTTPException:
        raise
    except RunnerScopeDenied as error:
        raise HTTPException(403, str(error), headers=_QA_HEADERS) from None
    except PermissionError as error:
        raise HTTPException(402, str(error))
    except ValueError as error:
        raise HTTPException(409, str(error))
    except UndeliveredValidation as error:
        raise HTTPException(503, str(error)) from error
    except Exception:
        raise HTTPException(
            503,
            "Validation could not complete. Check cycle history and credit balance before retrying.",
        )

    receipt = {
        "validation_cycle_id": cycle_id,
        "customer_account_id": customer_account_id,
    }
    if token_digest is not None:
        return JSONResponse(status_code=201, content=receipt, headers=_QA_HEADERS)
    return receipt


def _qa_runner_bearer_digest(request: Request, headers: dict[str, str]) -> str | None:
    """Return a credential digest, or None for the existing browser-auth path."""
    authorization = request.headers.getlist("authorization")
    if not authorization:
        return None

    # An explicit credential must be valid; never fall back to a browser session.
    if len(authorization) != 1:
        raise HTTPException(401, "Invalid service credential.", headers=headers)
    scheme, separator, token = authorization[0].partition(" ")
    if (
        scheme.lower() != "bearer"
        or not separator
        or not token
        or not all(33 <= ord(char) <= 126 for char in token)
    ):
        raise HTTPException(401, "Invalid service credential.", headers=headers)

    if os.environ.get("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower() != "qa":
        raise HTTPException(403, "Service access denied.", headers=headers)

    return sha256(token.encode("ascii")).hexdigest()


def _authorize_qa_runner_grant(
    db, customer_account_id: str, token_digest: str, headers: dict[str, str],
    *, permission: str = "reconcile_validation_request", denied_status: int = 403,
) -> None:
    """Require an active QA, account- and operation-scoped service grant."""
    if os.environ.get("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower() != "qa":
        raise HTTPException(403, "Service access denied.", headers=headers)
    grant = db.execute(
        """SELECT g.token_sha256
           FROM qa_service_grants g
           JOIN entry_accounts a
             ON a.customer_account_id=g.customer_account_id
            AND a.active=1
           WHERE g.service_identity=?
             AND g.customer_account_id=?
             AND g.environment=?
             AND g.permission=?
             AND g.active=1""",
        (
            _QA_RUNNER,
            customer_account_id,
            "qa",
            permission,
        ),
    ).fetchone()
    expected = grant["token_sha256"] if grant is not None else None
    if (
        not isinstance(expected, str)
        or len(expected) != 64
        or not expected.isascii()
        or not compare_digest(expected, token_digest)
    ):
        raise HTTPException(denied_status, "Service access denied.", headers=headers)


@router.get("/validation-cycles/by-request-key/{request_key}")
def retrieve_account_cycle_by_request_key(
    request: Request,
    request_key: str,
    customer_account_id: str,
):
    """Resolve an accepted submission without retrieving XML or running validation."""
    headers = {"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"}
    try:
        token_digest = _qa_runner_bearer_digest(request, headers)
        if token_digest is None:
            _authorized(request, customer_account_id)
        store = CycleStore().store
        with store.connection() as db:
            if token_digest is not None:
                # Authorize and resolve against the same database snapshot.
                db.execute("BEGIN")
                _authorize_qa_runner_grant(
                    db, customer_account_id, token_digest, headers
                )
            row = db.execute(
                """SELECT r.cycle_id
                   FROM cv_requests r
                   JOIN account_validation_cycles c
                     ON c.validation_cycle_id=r.cycle_id
                    AND c.customer_account_id=r.account_id
                   JOIN cv_cycles v ON v.cycle_id=r.cycle_id
                   WHERE r.account_id=? AND r.request_key=?""",
                (customer_account_id, request_key),
            ).fetchone()
    except sqlite3.Error:
        # A failed read is not evidence that the host did not accept the request.
        raise HTTPException(
            503, "Validation request evidence is unavailable.", headers=headers
        ) from None

    if row is None:
        raise HTTPException(
            404, "Validation request not found in this account.", headers=headers
        )
    return JSONResponse(
        content={
            "customer_account_id": customer_account_id,
            "request_key": request_key,
            "validation_cycle_id": row["cycle_id"],
        },
        headers=headers,
    )


@router.get("/validation-cycles/{validation_cycle_id}")
def retrieve_account_cycle(
    request: Request,
    validation_cycle_id: str,
    customer_account_id: str,
):
    token_digest = _qa_runner_bearer_digest(request, _QA_HEADERS)
    if token_digest is None:
        _authorized(request, customer_account_id)
        saved = CycleStore().detail(validation_cycle_id, customer_account_id)
        if saved is None:
            raise HTTPException(404, "Validation cycle not found in this account.")
        return saved

    def reauthorize(db):
        _authorize_qa_runner_grant(
            db, customer_account_id, token_digest, _QA_HEADERS,
            permission="read_validation_result", denied_status=401,
        )

    try:
        saved = CycleStore().qa_runner_detail(
            validation_cycle_id, customer_account_id, actor_id=_QA_RUNNER,
            reauthorize=reauthorize,
        )
    except sqlite3.Error:
        raise HTTPException(503, "Service result evidence unavailable.", headers=_QA_HEADERS) from None
    if saved is None:
        raise HTTPException(404, "Validation cycle not found in this account.", headers=_QA_HEADERS)
    return JSONResponse(content=saved, headers=_QA_HEADERS)


@router.get("/validation-runs/{run_id}")
def retrieve_recorded_run(request: Request, run_id: str):
    saved = CycleStore().run(run_id)
    if saved:
        run, account_id = saved
        _authorized(request, account_id)
        return run

    from app.api.routes import get_validation_run

    return get_validation_run(run_id)


def result_page(context, customer_account_id, cycle_id, *, review_only=False):
    saved = CycleStore().detail(
        cycle_id, customer_account_id,
        reviewer_id=context["user_account_id"] if review_only else None,
    )
    if saved is None:
        raise HTTPException(
            404, "Validation cycle not found in this account."
        )

    cycle, result = saved["cycle"], saved["current_result"]

    def e(value):
        return escape(str(value), quote=True)

    title = (
        "Passed and closed"
        if cycle["state"] == "passed-and-closed"
        else cycle["state"].title()
    )
    content = "<p>No actionable result is available yet.</p>"

    if result:
        run = result["validation_run"]
        schema_blocked = (
            run.get("data_validation_stage") == "NOT_RUN_SCHEMA_GATE"
        )

        coverage = "".join(
            f'<li>{e(item["constraint_set_id"])} — {e(item["version"])}; '
            f'{e(item["supported_rule_count"])} supported rules of '
            f'{e(item["published_row_count"])} published rows; '
            f'worksheet {e(item["worksheet"])}</li>'
            for item in result["constraint_sets"]
        )
        findings = "".join(
            f'<li><strong>{e(finding.get("rule_id") or "Schema")}</strong>: '
            f'{e(finding.get("finding") or finding.get("message") or "")}'
            f'<p>XML context: {e(finding.get("data_location") or "/")}</p></li>'
            for finding in result["findings"]
        )

        if schema_blocked:
            coverage_heading = "Schema assessment and selected constraints"
            coverage_description = (
                '<p data-testid="schema-gate-explanation">'
                "The report failed the governed XML schema assessment. "
                "Data validation was not run. Correct the schema findings "
                "before submitting the corrected report.</p>"
                '<p data-testid="data-validation-stage" '
                'data-stage="NOT_RUN_SCHEMA_GATE">'
                "Data validation: not run because schema validation failed."
                "</p>"
                "<p>The constraint sets below were selected, but none of "
                "their data constraints were evaluated. SHACL execution "
                "was not performed by this run.</p>"
            )
            coverage_details_label = "Selected and evaluated coverage"
        else:
            coverage_heading = "Coverage evaluated"
            coverage_description = (
                "<p>The production engine performed the governed XSD "
                "assessment and the selected supported workbook rules. "
                "This result does not certify compliance outside that "
                "coverage. SHACL execution was not performed by this run.</p>"
            )
            coverage_details_label = "Exact evaluated coverage"

        content = f'''<p>Result: {e(result["validation_result_id"])}</p>
<p>Submission: {e(result["validation_submission_id"])}</p>
<p>Attempt: {e(result["validation_attempt_id"])}</p>
<p>Run: {e(result["validation_run_id"])}</p>
<h2>{coverage_heading}</h2>
<p>Schema reference: {e(result["schema"]["version"])}</p>
{coverage_description}
<ul>{coverage}</ul>
<details>
<summary>{coverage_details_label}</summary>
<pre>{e(json.dumps(result["constraint_sets"], indent=2))}</pre>
</details>
<h2>Findings</h2>
<ul>{findings}</ul>'''

    packages = "".join(
        f'<li>{e(submission["package_name"])}</li>'
        for submission in saved["submissions"]
    )
    destination = "/" if review_only else "/validation/?" + urlencode(
        {"customer_account_id": customer_account_id}
    )

    return HTMLResponse(
        f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Account validation result</title>
<link rel="stylesheet" href="/assets/css/site.css">
</head>
<body>
<main class="content-section">
<p>Signed in as {e(context["display_name"])}</p>
<section data-validation-cycle-id="{e(cycle_id)}"
         data-cycle-state="{e(cycle["state"])}">
<h1>{e(title)}</h1>
<p>Cycle: {e(cycle_id)}</p>
<ul>{packages}</ul>
{content}
</section>
<p><a href="{e(destination)}">{"Home" if review_only else "Account validation"}</a></p>
</main>
</body>
</html>''',
        headers={"Cache-Control": "no-store"},
    )
