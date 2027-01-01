import json
from datetime import datetime, timezone
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as onboarding
import logging
import httpx
import asyncio
import sqlite3
import math
import os
import sys
from decimal import Decimal
from contextlib import asynccontextmanager, contextmanager
from threading import Lock
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from http.client import HTTPException as HttpProtocolError
from urllib.request import Request as HttpRequest

from rdflib import Graph, Literal, Namespace, RDF
from app.adapters import customer_rdf_store
import re
import traceback
from urllib.parse import quote
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette._utils import get_route_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from pydantic import BaseModel, ConfigDict
from workos import WorkOSClient
from app.railway_storage import StorageBinding, startup_storage

from app.api.routes import router
from app.core.config import settings
from app.services.user_accounts import UserAccount, create_user_account
from app.api import customer_validation_entry
from app.adapters.stripe_checkout import configured_checkout
from app.core.service_credentials import load_storage_settings
from app.api.customer_validation_entry import router as customer_validation_entry_router
from app.core.service_credentials import credentials_for, load_service_credentials


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SITE_DIRECTORY = PROJECT_ROOT / "site"
ACTIVE_CONFIGURATION_FILE = (
    PROJECT_ROOT / "config" / "configuration.ttl"
)

SESSION_COOKIE_NAME = "wos_session"
ACCOUNT_SETUP_PATH = "/account/setup"


def session_cookie_name(base: str) -> str:
    """Use separate secure cookie names on the shared Railway origin."""
    return {"/uad": "__Secure-uad-session", "/uad-qa": "__Secure-uad-qa-session"}.get(
        base.rstrip("/"), SESSION_COOKIE_NAME
    )


class AccountSetupRequest(BaseModel):
    """Shared UAD account data and an optional company association."""

    model_config = ConfigDict(extra="forbid")

    user_data: dict[str, str]
    company_id: str | None = None


class _ApplicationUserAccountIdGenerator:
    def new_user_account_id(self) -> str:
        return f"user-{uuid4()}"


class _ApplicationUserAccountRepository:
    """Store account records in the current application process."""

    def __init__(self, application: FastAPI) -> None:
        self.application = application

    def company_exists(self, company_id: str) -> bool:
        return company_id in self.application.state.companies

    def add(self, user_account: UserAccount) -> None:
        self.application.state.user_accounts[
            user_account.user_account_id
        ] = user_account


def _user_account_response(
    account: UserAccount,
) -> dict[str, object]:
    return {
        "user_account_id": account.user_account_id,
        "user_data": dict(account.user_data),
        "company_id": account.company_id,
        "account_kind": account.account_kind.value,
    }


def _graphdb_http_failure_category(status: int) -> str:
    if status == 401:
        return "authentication failed"
    if status == 403:
        return "access denied"
    if 500 <= status <= 599:
        return "service unavailable"
    return "unexpected response"


def verify_graphdb_availability(configuration_file: Path, *, storage: StorageBinding | None = None) -> None:
    """Verify the deployment's graph service within configured bounds, without exposing raw errors."""
    cfg = Namespace("https://dynamicontology.com/uad36/configuration#")
    try:
        graph = Graph().parse(configuration_file, format="turtle")
    except Exception:
        raise RuntimeError(
            "GraphDB startup configuration is unreadable or invalid Turtle. "
            "Check startup_configuration_file."
        ) from None
    configurations = list(graph.subjects(RDF.type, cfg.ApplicationConfiguration))
    if len(configurations) != 1:
        raise RuntimeError("Expected exactly one active application configuration.")
    endpoints = list(graph.objects(configurations[0], cfg.graphdbEndpoint))
    if len(endpoints) != 1:
        raise RuntimeError(
            "Expected exactly one configured GraphDB endpoint. "
            "Set cfg:graphdbEndpoint in the startup configuration."
        )
    endpoint = str(endpoints[0]).rstrip("/")
    if storage is not None:
        storage.verify_endpoint(endpoint)
    try:
        parsed = urlsplit(endpoint)
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and not parsed.query and not parsed.fragment
            and parsed.username is None and parsed.password is None
            and not any(ord(character) <= 32 or ord(character) == 127 for character in endpoint)
        )
        # Accessing port also validates malformed/out-of-range port numbers.
        parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise RuntimeError(
            "Invalid GraphDB service endpoint. Use an HTTP(S) service URL "
            "without credentials, query parameters, or fragments."
        ) from None

    def numeric_setting(predicate, requirement):
        values = list(graph.objects(configurations[0], predicate))
        if len(values) == 1 and isinstance(values[0], Literal):
            value = values[0].toPython()
            if type(value) in (int, float, Decimal):
                return value
        raise RuntimeError(requirement)

    timeout_error = (
        "Expected exactly one cfg:graphdbStartupTimeoutSeconds value. "
        "Set a positive finite numeric timeout in seconds."
    )
    try:
        timeout = float(numeric_setting(cfg.graphdbStartupTimeoutSeconds, timeout_error))
    except (OverflowError, ValueError):
        raise RuntimeError(timeout_error) from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise RuntimeError(timeout_error)

    attempts_error = (
        "Expected exactly one cfg:graphdbStartupMaxAttempts value. "
        "Set a positive integer attempt limit."
    )
    attempts = numeric_setting(cfg.graphdbStartupMaxAttempts, attempts_error)
    if type(attempts) is not int or attempts <= 0:
        raise RuntimeError(attempts_error)

    request = HttpRequest(
        endpoint + "/repositories",
        headers={"Accept": "application/sparql-results+json"},
        method="GET",
    )
    for _ in range(attempts):
        category = None
        try:
            with customer_rdf_store.urlopen(request, timeout=timeout) as response:
                if response.status != 200:
                    category = _graphdb_http_failure_category(response.status)
                else:
                    payload = json.loads(response.read())
                    valid_payload = (
                        isinstance(payload, dict)
                        and isinstance(payload.get("head"), dict)
                        and isinstance(payload["head"].get("vars"), list)
                        and "id" in payload["head"]["vars"]
                        and isinstance(payload.get("results"), dict)
                        and isinstance(payload["results"].get("bindings"), list)
                    )
                    if not valid_payload:
                        category = "unexpected response"
        except HTTPError as error:
            category = _graphdb_http_failure_category(error.code)
            error.close()
        except OverflowError:
            raise RuntimeError(timeout_error) from None
        except TimeoutError:
            category = "timeout"
        except URLError as error:
            category = "timeout" if isinstance(error.reason, TimeoutError) else "connection failed"
        except (ConnectionError, OSError):
            category = "connection failed"
        except (ValueError, HttpProtocolError):
            category = "unexpected response"

        if category not in {"timeout", "connection failed", "service unavailable"}:
            break

    if category is not None:
        # Fixed category and validated endpoint only. Never include server
        # bodies, HTTP reason text, credentials, or a chained transport error.
        raise RuntimeError(
            f"GraphDB availability check failed at {endpoint}: {category}. "
            "Startup stopped; correct the service or access configuration and restart UAD."
        ) from None
    logging.getLogger("uvicorn.error").info("GraphDB availability verified.")


_credential_lock = Lock()


@contextmanager
def _active_credentials(application: FastAPI):
    """Share one snapshot across overlapping lifespans of the same UAD app."""
    state = application.state
    with _credential_lock:
        if not getattr(state, "_credential_users", 0):
            state._credentials = load_service_credentials(
                provider_configured=customer_validation_entry._checkout_provider is not None,
            )
            state._configured_checkout, state._checkout_error_setting = configured_checkout(
                state._credentials
            )
            state._credential_users = 0
        state._credential_users += 1
    try:
        yield state._credentials
    finally:
        with _credential_lock:
            state._credential_users -= 1
            if not state._credential_users:
                del state._configured_checkout, state._checkout_error_setting
                del state._credentials


def _disable_linux_memory_dumps() -> None:
    """Prevent kernel core dumps even when the host pipes them to a collector."""
    import ctypes

    # Linux UAPI, <linux/prctl.h>. prctl takes an int and four unsigned longs.
    pr_get_dumpable = 3
    pr_set_dumpable = 4
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    prctl.restype = ctypes.c_int
    if prctl(pr_set_dumpable, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Cannot disable Linux core dumps")
    if prctl(pr_get_dumpable, 0, 0, 0, 0) != 0:
        raise RuntimeError("Linux process dump protection could not be verified.")


def _protect_shared_process() -> None:
    """Apply ADR-0024 before loading credentials into a shared worker."""
    deployment = os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "local").strip().lower()
    if deployment in {"local", "development", "test"}:
        return
    if deployment not in {"qa", "staging", "production"}:
        raise RuntimeError("Invalid UAD_DEPLOYMENT_ENVIRONMENT. Check the deployment settings.")
    if sys.platform != "linux":
        raise RuntimeError("Shared UAD deployments require Linux core dump protection.")
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if resource.getrlimit(resource.RLIMIT_CORE) != (0, 0):
            raise RuntimeError("Core-file limits could not be verified.")
        if os.name == "posix":
            _disable_linux_memory_dumps()
    except (ImportError, AttributeError, OSError, ValueError, RuntimeError) as error:
        raise RuntimeError(
            "UAD startup stopped. Verify Linux core dump protection for this worker."
        ) from error


def _refresh_payout_arrangement(provider, destination):
    """Keep confirmation evidence separate from purchases and payout events."""
    log = logging.getLogger("uad.payments")
    if provider is None:
        log.warning("Payout verification unavailable. Check the configured payment provider.")
        return
    try:
        arrangement = provider.payout_arrangement(destination)
    except (ValueError, httpx.HTTPError):
        # Provider response details may contain sensitive bank information.
        arrangement = None
    key = (provider.merchant_environment, provider.merchant_account_id)
    try:
        with CustomerValidationStore().connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS merchant_payout_arrangements (
                environment TEXT NOT NULL, merchant TEXT NOT NULL, document TEXT NOT NULL,
                PRIMARY KEY (environment, merchant))""")
            if arrangement is None:
                # Never present an earlier confirmation as current after a failed check.
                db.execute("""UPDATE merchant_payout_arrangements
                              SET document=json_set(document, '$.status', 'unconfirmed')
                              WHERE environment=? AND merchant=?""", key)
                log.warning("Payout destination unconfirmed. Check UAD_PAYMENT_PAYOUT_DESTINATION_ID.")
                return
            db.execute("""INSERT INTO merchant_payout_arrangements VALUES (?, ?, ?)
                          ON CONFLICT(environment, merchant) DO UPDATE SET document=excluded.document""",
                       (*key, json.dumps(arrangement)))
    except (sqlite3.Error, OSError):
        log.error("Unable to persist payout confirmation. Check the customer store.")


@asynccontextmanager
async def application_lifespan(application: FastAPI):
    shared = os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "local").strip().lower() in {"qa", "staging", "production"}
    storage = startup_storage(load_storage_settings())
    _protect_shared_process()
    with _active_credentials(application) as credentials:
        configuration = application.state.startup_configuration_file
        if storage is None:
            verify_graphdb_availability(configuration)
        else:
            verify_graphdb_availability(configuration, storage=storage)
        destination = os.getenv("UAD_PAYMENT_PAYOUT_DESTINATION_ID")
        if destination:
            await asyncio.to_thread(_refresh_payout_arrangement,
                                    application.state._configured_checkout, destination)
        async with _existing_lifespan(application) as state:
            yield {**(state or {}), "service_credentials": credentials, "shared_deployment": shared}


_introductory_offer_lock = Lock()


def configure_introductory_offer(application: FastAPI, terms: dict) -> None:
    """Publish approved terms from server configuration only, without issuing credits."""
    offer = onboarding.validated_introductory_offer(terms)
    version = offer["version"]
    with _introductory_offer_lock:
        state = application.state
        versions = getattr(state, "_introductory_offer_versions", {}).copy()
        # Include any offer supplied directly by an earlier startup path.
        current = getattr(state, "introductory_offer", None)
        if current is not None:
            active = onboarding.validated_introductory_offer(current)
            versions.setdefault(active["version"], active)
        if version in versions and versions[version] != offer:
            raise onboarding.InvalidIntroductoryOffer()

        # Retain prior versions independently of the active offer and caller's draft.
        versions[version] = offer.copy()
        state._introductory_offer_versions = versions
        state.introductory_offer = offer


app = FastAPI(title=settings.app_name, version="0.1.0")


@app.exception_handler(RequestValidationError)
async def reject_invalid_request_without_echo(request: Request, error: RequestValidationError):
    """IS-4R1S2: reject invalid input without echoing submitted values.

    FastAPI's default 422 repeats each rejected value ("input") and its
    validation context ("ctx"). A caller may have sent raw card credentials
    or other secrets, so keep only the error type, field location and
    message. The field location still identifies what was rejected.
    """
    details = [
        {"type": item.get("type"), "loc": list(item.get("loc", ())), "msg": item.get("msg")}
        for item in error.errors()
    ]
    if (request.scope.get("endpoint") is customer_validation_entry.start_credit_checkout
            and isinstance(error.body, dict)
            and any(d["loc"] == ["body", "quantity"] and d["type"] == "extra_forbidden"
                    for d in details)):
        from starlette.concurrency import run_in_threadpool

        await run_in_threadpool(customer_validation_entry.log_rejected_checkout_quantity, request, error.body)
    return JSONResponse({"detail": details}, status_code=422)


_existing_lifespan = app.router.lifespan_context
app.router.lifespan_context = application_lifespan
# Deployment dependencies and workbook selection have separate configuration
# references. Both start with the selected environment, but selecting a
# workbook registry must not replace the deployment's GraphDB configuration.
# A custom deployment must explicitly set startup_configuration_file before
# entering the lifespan. Missing or invalid startup settings still fail closed.
app.state.startup_configuration_file = ACTIVE_CONFIGURATION_FILE
app.state.configuration_file = ACTIVE_CONFIGURATION_FILE
app.state.workos_identity_account_links: dict[str, str] = {}
app.state.user_accounts: dict[str, UserAccount] = {}
app.state.companies: dict[str, object] = {}
app.state.authorized_company_ids_by_workos_user: dict[str, set[str]] = {}


def _authenticated_workos_user(
    request: Request,
    workos: WorkOSClient,
) -> dict[str, object] | None:
    base = customer_validation_entry.session_cookie_path(request)
    if base != "/" and credentials_for(request).get("WORKOS_REDIRECT_URI") != (
        f"https://dynamicontology.com{base}/auth/callback"
    ):
        return None
    sealed_session = request.cookies.get(session_cookie_name(base))
    cookie_password = credentials_for(request).get("WORKOS_COOKIE_PASSWORD")

    if not sealed_session or not cookie_password:
        return None

    try:
        session = workos.user_management.load_sealed_session(
            session_data=sealed_session,
            cookie_password=cookie_password,
        )
        authentication = session.authenticate()
    except Exception:
        return None

    if not getattr(authentication, "authenticated", False):
        return None

    if customer_validation_entry.session_ended(request, authentication):
        return None

    user = getattr(authentication, "user", None)
    if hasattr(user, "to_dict"):
        user = user.to_dict()

    if not isinstance(user, dict) or not user.get("id"):
        return None

    return user


@app.middleware("http")
async def protect_validation_with_workos_session(
    request: Request,
    call_next,
):
    if (
        request.method == "POST"
        and get_route_path(request.scope) == "/validate/uad36"
    ):
        client_id = credentials_for(request).get("WORKOS_CLIENT_ID")
        redirect_uri = credentials_for(request).get("WORKOS_REDIRECT_URI")

        if not all((value or "").strip() for value in (
            client_id, redirect_uri, credentials_for(request).get("WORKOS_API_KEY"), credentials_for(request).get("WORKOS_COOKIE_PASSWORD")
        )):
            return JSONResponse(
                status_code=503,
                content={
                    "detail": (
                        "Hosted AuthKit sign-in is not configured."
                    )
                },
            )

        workos = WorkOSClient(
            api_key=credentials_for(request).get("WORKOS_API_KEY"),
            client_id=client_id,
        )

        user = _authenticated_workos_user(request, workos)

        if user:
            workos_user_id = user["id"]
            account_links = getattr(
                request.app.state,
                "workos_identity_account_links",
                {},
            )

            if account_links.get(workos_user_id):
                return await call_next(request)

            # IT-79R3S3: commercial onboarding persists links across processes.
            # Resolve current permissions without caching a membership or grant.
            store = CustomerValidationStore()
            customer = store.user_for_identity(str(workos_user_id))
            if customer is not None:
                context = customer_validation_entry.linked_account_context(
                    store, customer, landing_only=True,
                )
                if context.get("phone_verification_required"):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "A verified phone number is required for account validation."},
                    )
                if not any(account["can_validate"] for account in context["accounts"]):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "An active validation membership is required."},
                    )
                return await call_next(request)

            return RedirectResponse(
                url=ACCOUNT_SETUP_PATH,
                status_code=303,
            )

        if request.scope.get("root_path", "").rstrip("/") in ("/uad", "/uad-qa"):
            return customer_validation_entry.start_customer_sign_in(request)

        authorization_url = (
            workos.user_management.get_authorization_url(
                provider="authkit",
                redirect_uri=redirect_uri,
            )
        )
        return RedirectResponse(
            url=authorization_url,
            status_code=303,
        )

    return await call_next(request)


def _qa_runner_cycle_operation(method: str, path: str) -> bool:
    """Only these routes have the runner's durable, operation-scoped grants."""
    parts = path.split("/")
    if method == "POST":
        return path == "/validation-cycles" or (
            len(parts) == 4 and parts[:2] == ["", "validation-cycles"]
            and bool(parts[2]) and parts[3] == "resubmit"
        )
    if method == "GET":
        return (
            len(parts) == 3 and parts[:2] == ["", "validation-cycles"]
            and bool(parts[2])
        ) or (
            len(parts) == 4 and parts[:3] == ["", "validation-cycles", "by-request-key"]
            and bool(parts[3])
        )
    return False


def _independent_human_session(request: Request, token: str) -> bool:
    """Preserve existing human requests with an unrelated diagnostic header.

    A registered service credential, including a revoked grant, may never
    borrow a human session. The lookup is read-only and is not authorization
    to perform any operation. Human endpoints still enforce their own policy.
    """
    from contextlib import closing
    from hashlib import sha256

    identity = customer_validation_entry._verified_identity(request)
    if not identity or not identity.get("id"):
        return False

    path = CustomerValidationStore().path
    if not path.exists():
        return True  # No customer store, hence no registered service grant.

    digest = sha256(token.encode("ascii")).hexdigest()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='qa_service_grants'"
        ).fetchone():
            return True
        return db.execute(
            """SELECT 1 FROM qa_service_grants
               WHERE service_identity=? AND token_sha256=? LIMIT 1""",
            ("UAD_DEPLOYMENT_TEST_RUNNER", digest),
        ).fetchone() is None


@app.middleware("http")
async def restrict_service_operations(request: Request, call_next):
    """Reject unscoped service calls before dispatch or data access.

    The allowed cycle endpoints check the deployment, bearer digest,
    account, active grant, operation and ownership as applicable. Nothing
    outside this list can acquire authority merely by supplying a bearer.
    """
    from starlette.concurrency import run_in_threadpool

    authorization = request.headers.getlist("authorization")
    if not authorization or _qa_runner_cycle_operation(
        request.method, get_route_path(request.scope)
    ):
        return await call_next(request)

    headers = {"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"}
    scheme, separator, token = authorization[0].partition(" ")
    if (
        len(authorization) != 1 or scheme.lower() != "bearer"
        or not separator or not token or not all(33 <= ord(char) <= 126 for char in token)
    ):
        return JSONResponse(
            status_code=401, content={"detail": "Invalid service credential."},
            headers=headers,
        )

    try:
        independent_human = await run_in_threadpool(_independent_human_session, request, token)
    except HTTPException:
        # Authentication errors raised before routing must not escape middleware.
        return JSONResponse(
            status_code=403, content={"detail": "Service access denied."}, headers=headers,
        )
    except (sqlite3.Error, OSError):
        return JSONResponse(
            status_code=503, content={"detail": "Service authorization unavailable."},
            headers=headers,
        )

    if independent_human:
        return await call_next(request)
    return JSONResponse(
        status_code=403, content={"detail": "Service access denied."}, headers=headers,
    )


class AppraiserVerificationRetry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer_account_id: str


@app.post("/account/appraiser-verification/retry")
def retry_appraiser_verification(request: Request, payload: AppraiserVerificationRetry):
    user = customer_validation_entry._verified_identity(request)
    if not user:
        raise HTTPException(401, "Sign in to retry verification.")
    if user.get("email_verified") is not True:
        raise HTTPException(403, "Verify your sign-in email first.")
    if (request.headers.getlist("origin") != [str(request.base_url).rstrip("/")]
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"):
        raise HTTPException(403, "Verification requires a same-origin request.")
    try:
        granted = onboarding.retry_appraiser_verification(
            CustomerValidationStore(), identity_id=str(user["id"]),
            account_id=payload.customer_account_id,
            offer=getattr(request.app.state, "introductory_offer", None),
            registry=getattr(request.app.state, "asc_registry", None),
            now=datetime.now(timezone.utc),
        )
    except onboarding.CustomerInvitationActivationDenied:
        raise HTTPException(403, "Verification retry is unavailable for this account.") from None
    except onboarding.InvalidIntroductoryOffer:
        raise HTTPException(503, "Introductory offer terms are unavailable.") from None
    except onboarding.RegistryUnavailable:
        raise HTTPException(503, "Verification remains pending. Try again later.") from None
    except onboarding.InvalidLicense:
        raise HTTPException(422, "Check your name, license number and issuing state.") from None
    return {"customer_account_id": payload.customer_account_id,
            "verification_status": "verified", "granted_credits": granted}


@app.post(
    ACCOUNT_SETUP_PATH,
    status_code=201,
    response_model=None,
)
def complete_account_setup(
    request: Request,
    account_request: AccountSetupRequest,
) -> dict[str, object] | JSONResponse:
    """Create an account or return the account already linked to this identity."""

    api_key = credentials_for(request).get("WORKOS_API_KEY")
    client_id = credentials_for(request).get("WORKOS_CLIENT_ID")
    cookie_password = credentials_for(request).get("WORKOS_COOKIE_PASSWORD")

    if not api_key or not client_id or not cookie_password:
        raise HTTPException(
            status_code=503,
            detail="WorkOS authentication is not configured.",
        )

    workos = WorkOSClient(
        api_key=api_key,
        client_id=client_id,
    )
    user = _authenticated_workos_user(request, workos)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="A validated WorkOS session is required.",
        )

    workos_user_id = str(user["id"])
    forbidden_user_data = {
        "password",
        "password_hash",
        "credential",
        "credentials",
    }
    supplied_keys = {
        key.casefold()
        for key in account_request.user_data
    }
    if supplied_keys.intersection(forbidden_user_data):
        raise HTTPException(
            status_code=422,
            detail="UAD account data must not contain credentials.",
        )

    # Explicit customer signup is separate from legacy user/company linking.
    fields = account_request.user_data
    if "account_type" in fields or "account_display_name" in fields:
        if account_request.company_id is not None:
            raise HTTPException(422, "Joining an existing company requires separate authorization.")
        email = user.get("email")
        if user.get("email_verified") is not True or not isinstance(email, str) or not email.strip():
            raise HTTPException(403, "Verify your sign-in email before completing signup.")
        personal = {"display_name", "phone_number", "account_type", "account_display_name"}
        license_fields = {"license_number", "issuing_state"}
        license_options = {}
        if license_fields.intersection(fields):
            license_options = {
                "offer": getattr(request.app.state, "introductory_offer", None),
                "license_pair": (fields.get("license_number"), fields.get("issuing_state")),
                "registry": getattr(request.app.state, "asc_registry", None),
            }
        information = {key: value for key, value in fields.items()
                       if key not in personal and key not in license_fields}
        information["display_name"] = fields.get("account_display_name", "")
        data = onboarding.InvitationOnboardingData(
            display_name=fields.get("display_name", ""),
            phone_number=fields.get("phone_number", ""),
            account_type=fields.get("account_type", ""),
            account_information=information,
        )
        try:
            signup = onboarding.register_customer_without_offer(
                CustomerValidationStore(),
                identity=onboarding.SignedInIdentity(workos_user_id, email.strip(), True),
                onboarding_data=data, now=datetime.now(timezone.utc), **license_options,
            )
        except onboarding.InvalidIntroductoryOffer:
            raise HTTPException(503, "Introductory offer terms are unavailable.") from None
        except onboarding.RegistryUnavailable:
            raise HTTPException(503, "License verification is temporarily unavailable.") from None
        except onboarding.InvalidLicense:
            raise HTTPException(422, "Check your name, license number and issuing state.") from None
        except onboarding.CustomerInvitationActivationDenied as exc:
            if exc.reason_code == "invitation_required":
                raise HTTPException(409, "Use your pending invitation to complete signup.") from None
            raise HTTPException(409, "Customer signup is unavailable for this identity.") from None
        except ValueError:
            raise HTTPException(422, "Check your name, phone and account information.") from None
        return JSONResponse(
            status_code=200 if signup.reason_code == "already_registered" else 201,
            content={"user_account_id": signup.user_account_id,
                     "customer_account_id": signup.customer_account_id,
                     "granted_credits": signup.granted_credits,
                     **({"verification_status": signup.verification_status}
                        if signup.verification_status else {}),
                     "landing_url": "/"},
        )

    account_links = request.app.state.workos_identity_account_links
    existing_account_id = account_links.get(workos_user_id)

    if existing_account_id:
        existing_account = request.app.state.user_accounts.get(
            existing_account_id
        )
        if existing_account is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "The WorkOS identity link does not resolve to a "
                    "local UAD account."
                ),
            )

        return JSONResponse(
            status_code=200,
            content=_user_account_response(existing_account),
        )

    company_id = account_request.company_id
    if company_id is not None:
        authorized_company_ids = (
            request.app.state.authorized_company_ids_by_workos_user.get(
                workos_user_id,
                set(),
            )
        )
        if company_id not in authorized_company_ids:
            raise HTTPException(
                status_code=403,
                detail=(
                    "The WorkOS identity is not authorized to join "
                    "that company."
                ),
            )

    repository = _ApplicationUserAccountRepository(request.app)

    try:
        account = create_user_account(
            user_data=account_request.user_data,
            company_id=company_id,
            id_generator=_ApplicationUserAccountIdGenerator(),
            account_repository=repository,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail=str(error),
        ) from error

    account_links[workos_user_id] = account.user_account_id

    return _user_account_response(account)



def _callback_error_details(error: Exception, secrets: list[str]) -> str:
    """Report the exception and locations without source lines or local values."""
    locations = "\n".join(
        f"  {frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(error.__traceback__)
    )
    details = f"{type(error).__name__}: {error}\n{locations}"
    for secret in sorted(set(secrets), key=len, reverse=True):
        if secret:
            details = details.replace(secret, "[REDACTED]")
            details = details.replace(quote(secret, safe=""), "[REDACTED]")
    details = re.sub(r"sk_(?:test|live)_[A-Za-z0-9_-]+", "[REDACTED]", details)
    details = re.sub(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", "[REDACTED]", details)
    details = re.sub(
        r"(?i)(bearer\s+)[^\s,\"']+",
        r"\1[REDACTED]", details,
    )
    details = re.sub(
        r"(?i)((?:access_token|refresh_token|api_key|cookie_password|code)"
        r"[\"']?\s*[:=]\s*[\"']?)[^\s&,}\"']+",
        r"\1[REDACTED]", details,
    )
    return details


@app.get("/auth/callback")
def workos_authentication_callback(
    request: Request,
    code: str | None = None,
):
    if not code:
        return JSONResponse(
            status_code=400,
            content={"detail": "An authentication code is required."},
        )

    api_key = credentials_for(request).get("WORKOS_API_KEY")
    client_id = credentials_for(request).get("WORKOS_CLIENT_ID")
    cookie_password = credentials_for(request).get("WORKOS_COOKIE_PASSWORD")

    if not api_key or not client_id or not cookie_password:
        return JSONResponse(
            status_code=503,
            content={
                "detail": (
                    "WorkOS authentication is not configured."
                )
            },
        )

    destination = customer_validation_entry.registration_return(request, cookie_password)
    diagnostic_secrets = [api_key, cookie_password, code]
    stage = "create WorkOS client"
    try:
        workos = WorkOSClient(
            api_key=api_key,
            client_id=client_id,
        )
        stage = "exchange authorization code"
        authentication = workos.user_management.authenticate_with_code(
            code=code,
        )
        diagnostic_secrets.extend(
            value for value in (
                getattr(authentication, "access_token", None),
                getattr(authentication, "refresh_token", None),
            ) if isinstance(value, str)
        )
        stage = "convert authenticated user"
        user = authentication.user.to_dict()
        stage = "convert impersonator"
        impersonator = (
            authentication.impersonator.to_dict()
            if authentication.impersonator is not None
            else None
        )
        stage = "load session sealing helper"
        from workos.session import seal_session_from_auth_response

        stage = "seal session cookie"
        sealed_session = seal_session_from_auth_response(
            access_token=authentication.access_token,
            refresh_token=authentication.refresh_token,
            user=user,
            impersonator=impersonator,
            cookie_password=cookie_password,
        )
    except Exception as error:
        diagnostic_id = uuid4().hex
        logging.getLogger("uvicorn.error").error(
            "WorkOS callback failed diagnostic_id=%s stage=%s\n%s",
            diagnostic_id,
            stage,
            _callback_error_details(error, diagnostic_secrets),
        )
        return JSONResponse(
            status_code=401,
            content={
                "detail": (
                    "The WorkOS authentication result could not be validated."
                ),
                "diagnostic_id": diagnostic_id
            },
        )

    response = RedirectResponse(url=destination, status_code=303)
    if destination != "/":
        customer_validation_entry.clear_registration_return(response)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    response.set_cookie(
        key=session_cookie_name(request.scope.get("root_path", "")),
        value=sealed_session,
        httponly=True,
        secure=True,
        samesite="lax",
        path=customer_validation_entry.session_cookie_path(request),
    )
    return response


class SharedErrorMiddleware:
    """Keep unhandled HTTP failures private while preserving a support reference."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope.get("state", {}).get("shared_deployment"):
            await self.app(scope, receive, send)
            return

        started = False

        async def track_start(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, track_start)
            return
        except Exception:
            # Do not forward exception text, request data or a raw traceback.
            diagnostic_id = uuid4().hex
            route = getattr(scope.get("route"), "name", None) or "unknown"
            logging.getLogger("uad.errors").error(
                "Unexpected request failure diagnostic_id=%s route=%s",
                diagnostic_id, route, extra={"diagnostic_id": diagnostic_id},
            )

        if started:
            # Headers have already been sent. Abort without chaining the original error.
            raise RuntimeError(f"Response interrupted. Reference {diagnostic_id}") from None

        headers = {"X-Diagnostic-ID": diagnostic_id, "Cache-Control": "no-store"}
        detail = "UAD could not complete this request. Please give support the reference below."
        if "text/html" in Request(scope).headers.get("accept", "").lower():
            response = HTMLResponse(
                "<!doctype html><html lang='en'><meta charset='utf-8'>"
                "<title>Request could not be completed</title>"
                f"<main><h1>Request could not be completed</h1><p>{detail}</p>"
                f"<p>Reference <code>{diagnostic_id}</code></p></main></html>",
                status_code=500, headers=headers,
            )
        else:
            response = JSONResponse(
                {"detail": detail, "diagnostic_id": diagnostic_id},
                status_code=500, headers=headers,
            )
        await response(scope, receive, send)


# Register last to cover failures in both the authentication middleware and routes.
app.add_middleware(SharedErrorMiddleware)
app.include_router(customer_validation_entry_router)
app.include_router(router)


class UADSite(StaticFiles):
    async def get_response(self, path, scope):
        # Only adapt the trusted landing template. Preserve normal static file
        # handling for local use, downloads, and every other resource.
        if (scope.get("root_path") and path in (".", "index.html")
                and scope["method"] in ("GET", "HEAD")):
            from starlette.concurrency import run_in_threadpool

            page = await run_in_threadpool((SITE_DIRECTORY / "index.html").read_text, encoding="utf-8")
            for attribute in ("href", "src", "action", "data-demo-destination"):
                page = page.replace(f'{attribute}="/', f'{attribute}="./')
            return HTMLResponse(page.replace('fetch("/health"', 'fetch("./health"'))
        return await super().get_response(path, scope)


app.mount(
    "/",
    UADSite(directory=SITE_DIRECTORY, html=True),
    name="site",
)