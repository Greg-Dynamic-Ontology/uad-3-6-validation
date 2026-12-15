"""Authenticated HTTP boundary for durable report-validation cycles."""

from functools import partial
from html import escape
import json
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from app.services.account_cycle_validation import (
    ROOT,
    CycleStore,
    UndeliveredValidation,
    submit_new_cycle,
)
from app.services.validation import validation_service


router = APIRouter()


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


@router.post("/validation-cycles", status_code=201)
async def create_account_cycle(request: Request, customer_account_id: str):
    # Authenticate before parsing client identities or touching storage.
    context = _authorized(request, customer_account_id)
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

    membership_id = payload.roster_membership_id
    if membership_id is not None:
        store = CycleStore().store
        with store.connection() as db:
            if not store.active_membership_for_validation(db, membership_id, customer_account_id):
                raise HTTPException(403, "An active roster membership is required.")

    try:
        cycle_id = await run_in_threadpool(
            partial(
                submit_new_cycle,
                account_id=customer_account_id,
                entitlement_id=payload.entitlement_id,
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

    return {
        "validation_cycle_id": cycle_id,
        "customer_account_id": customer_account_id,
    }


@router.get("/validation-cycles/{validation_cycle_id}")
def retrieve_account_cycle(
    request: Request,
    validation_cycle_id: str,
    customer_account_id: str,
):
    _authorized(request, customer_account_id)
    saved = CycleStore().detail(validation_cycle_id, customer_account_id)
    if saved is None:
        raise HTTPException(
            404, "Validation cycle not found in this account."
        )
    return saved


@router.get("/validation-runs/{run_id}")
def retrieve_recorded_run(request: Request, run_id: str):
    saved = CycleStore().run(run_id)
    if saved:
        run, account_id = saved
        _authorized(request, account_id)
        return run

    from app.api.routes import get_validation_run

    return get_validation_run(run_id)


def result_page(request, customer_account_id, cycle_id):
    context = _authorized(request, customer_account_id)
    saved = CycleStore().detail(cycle_id, customer_account_id)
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
    destination = "/validation/?" + urlencode(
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
<p><a href="{e(destination)}">Account validation</a></p>
</main>
</body>
</html>''',
        headers={"Cache-Control": "no-store"},
    )
