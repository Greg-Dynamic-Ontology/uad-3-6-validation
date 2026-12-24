"""ASGI entry point for the public website and the two UAD deployments."""

import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from starlette.datastructures import Headers, MutableHeaders, URL
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.routing import Mount, Route, Router
from starlette.types import ASGIApp, Receive, Scope, Send

from app.railway_worker import redeploy_test_worker as redeploy_test_worker


_PUBLIC_HOST = "dynamicontology.com"


def review_deployment_inventory(*, inventory) -> dict:
    """Review a trusted Railway snapshot without contacting any deployed service.

    Return only approved metadata. Raw configuration and adapter exceptions may
    contain secrets and must never appear in release evidence.
    """
    from app.railway_storage import _deployment_storage

    def blocked(reason):
        return {"accepted": False, "errors": [reason], "environments": {}, "worker": {}}

    environments = {}
    reserved = set()
    for name, prefix in (("production", "/uad"), ("qa", "/uad-qa")):
        base = f"https://{_PUBLIC_HOST}{prefix}"
        web, graph = f"{name}-app", f"{name}-graphdb"
        try:
            service = inventory[name]
            binding, _, _, _ = _deployment_storage(name, inventory)
            hostname = urlsplit(binding.repository_url).hostname
        except (KeyError, AttributeError, TypeError, ValueError, OSError, RuntimeError):
            return blocked(f"Missing or unsafe {name} deployment or storage bindings")
        if service.get("base_url") != base or service.get("routing_target") != web:
            return blocked(f"Invalid {name} application route")
        if service.get("graphdb_service") != graph or hostname != f"{graph}.railway.internal":
            return blocked(f"Invalid {name} private GraphDB service")
        build = service.get("build")
        if not isinstance(build, str) or not build.strip():
            return blocked(f"Missing {name} application build")
        environments[name] = {
            "build": build, "base_url": base, "routing_target": web,
            "volume_id": binding.volume_id, "graphdb_service": graph,
        }
        reserved.update((web, graph))

    worker = inventory.get("worker")
    if not isinstance(worker, dict) or worker.get("target") != environments["qa"]["base_url"]:
        return blocked("Worker must target the approved QA base")
    identity = worker.get("service")
    if (not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", identity)
            or identity.lower() in reserved):
        return blocked("Worker requires a separate service")
    return {
        "accepted": True, "errors": [], "environments": environments,
        "worker": {"service": identity, "target": environments["qa"]["base_url"]},
    }


def check_deployment_readiness(*, environment: str, inventory, checkout_ready,
                               transport: httpx.BaseTransport | None = None) -> dict:
    """Combine trusted release metadata with independent, read-only health signals.

    checkout_ready reads IT-98 evidence for the target. It must never initiate
    a transaction. Neither signal authorizes sales or certifies a live test.
    """
    from app.railway_storage import bind_storage

    binding = bind_storage(environment=environment, inventory=inventory)
    target = inventory[environment]
    prefix = "/uad" if environment == "production" else "/uad-qa"
    base = f"https://{_PUBLIC_HOST}{prefix}"
    callback = base + "/auth/callback"
    if target.get("base_url") != base or target.get("workos_callback") != callback:
        raise ValueError("Deployment base or WorkOS callback does not match the target")
    build = target.get("build")
    if not isinstance(build, str) or not build.strip():
        raise ValueError("A release build identifier is required")

    try:
        with httpx.Client(transport=transport, trust_env=False, follow_redirects=False,
                          timeout=10.0) as client:
            response = client.get(base + "/health")
            health = response.json() if response.status_code == 200 else None
            core_healthy = isinstance(health, dict) and health.get("status") == "ok"
    except (httpx.HTTPError, ValueError):
        core_healthy = False

    try:
        stripe_ready = checkout_ready(environment) is True
    except (httpx.HTTPError, OSError, ValueError, RuntimeError):
        stripe_ready = False

    return {
        "environment": environment, "build": build, "base_url": base,
        "workos_callback": callback, "volume_id": binding.volume_id,
        "sqlite_path": str(binding.sqlite_path), "repository_url": binding.repository_url,
        "core_healthy": core_healthy, "stripe_checkout_ready": stripe_ready,
    }


def promote_reviewed_build(
    *, actor: str, artifact: str, qa_passed: bool, production_approved: bool,
    services, deploy, audit,
) -> None:
    """The release operator supplies trusted approvals for this exact image.

    The deployment adapter must raise on failure. Only record a completed
    promotion after the adapter succeeds.
    """
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError("A release operator is required")
    if qa_passed is not True or production_approved is not True:
        raise PermissionError("Promotion requires QA success and production approval")
    if not isinstance(artifact, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", artifact):
        raise ValueError("An immutable image digest is required")

    qa = services["qa"]
    production = services["production"]
    if artifact != qa["artifact"]:
        raise ValueError("The requested image differs from the reviewed QA build")
    config = production["configuration"]
    if (qa is production or config is qa["configuration"] or config["base"] != "/uad"
            or not config["database"] or config["database"] == qa["configuration"]["database"]):
        raise ValueError("Production requires its own configuration and database")

    previous = production["artifact"]
    deploy(target="production", artifact=artifact, configuration=deepcopy(config))
    audit({
        "actor": actor,
        "target": "production",
        "build": artifact,
        "previous_version": previous,
        "time": datetime.now(timezone.utc).isoformat(),
    })


def rollback_unhealthy_build(
    *, actor: str, authorized: bool, target: str, services, stop_sales,
    compatible, deploy, recover, verify, audit,
) -> None:
    """Switch only the application image. Leave sales paused for operator review.

    Trusted adapters supply authorization, replay pending notifications and
    reconcile RDF against the original SQLite store. Commands raise or return
    False on failure. Compatibility and verification require explicit success.
    """
    if authorized is not True or not isinstance(actor, str) or not actor.strip():
        raise PermissionError("An authorized release operator is required")
    if target not in ("production", "qa"):
        raise ValueError("Unknown deployment target")
    service = services[target]
    if service["healthy"] is not False:
        raise ValueError("Rollback requires a failed health check")

    current, previous = service["artifact"], service["previous"]
    path = service["sqlite_path"]
    other = services["qa" if target == "production" else "production"]
    if service is other or not path or path == other.get("sqlite_path"):
        raise ValueError("Rollback requires isolated target storage")
    if not isinstance(previous, str) or not previous.strip() or previous == current:
        raise ValueError("A distinct previous build is required")

    reason = None
    stage = "stop_sales"
    try:
        if stop_sales(target) is False:
            raise RuntimeError("Could not suspend new sales")
        stage = "compatibility"
        try:
            safe = compatible(artifact=previous, sqlite_path=path) is True
        except Exception:
            # An unavailable schema check cannot authorize deployment.
            safe = False
        if not safe:
            reason = "Cannot confirm that the previous build can safely read the current schema."
            try:
                suspended = service["suspend_writes"](target) is not False
            except Exception:
                # Never surface raw adapter diagnostics to the operator.
                suspended = False
            if not suspended:
                reason += " Write suspension unconfirmed. Stop affected writes manually."
                raise RuntimeError(reason)
            reason += " Affected writes suspended pending an approved recovery plan."
            raise ValueError(reason)
        stage = "deployment"
        if deploy(target=target, artifact=previous) is False:
            raise RuntimeError("Previous build deployment failed")
        stage = "recovery"
        if recover(target=target, sqlite_path=path) is False:
            raise RuntimeError("Pending work recovery failed")
        stage = "verification"
        if verify(target) is not True:
            raise RuntimeError("Rollback verification failed")
        stage = "complete"
    finally:
        # Keep adapter exceptions and credentials out of deployment history.
        audit({
            "operation": "rollback", "actor": actor, "target": target,
            "previous_version": current, "build": previous,
            "stage": stage, "verified": stage == "complete",
            **({"reason": reason} if reason else {}),
            "time": datetime.now(timezone.utc).isoformat(),
        })


@dataclass(frozen=True)
class BrowserIsolationReview:
    scripts_share_origin: bool
    cookie_paths_provide_isolation: bool
    release_blocked: bool


def _browser_origin(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.query or parsed.fragment):
        raise ValueError("Invalid deployment base URL")
    default_port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname, parsed.port if parsed.port is not None else default_port


def review_browser_isolation(
    *, production_url: str, qa_url: str, production_cookie_path: str,
    qa_cookie_path: str, qa_trusted_to_production_standards: bool | None = None,
) -> BrowserIsolationReview:
    """Evaluate the release owner's decision for the approved Railway routes only."""
    production = _browser_origin(production_url)
    qa = _browser_origin(qa_url)
    approved_routes = (
        production == qa == ("https", _PUBLIC_HOST, 443)
        and urlsplit(production_url).path == production_cookie_path == "/uad"
        and urlsplit(qa_url).path == qa_cookie_path == "/uad-qa"
    )
    # Cookie paths limit delivery, but scripts retain same-origin access.
    return BrowserIsolationReview(
        scripts_share_origin=production == qa,
        cookie_paths_provide_isolation=False,
        release_blocked=not approved_routes or qa_trusted_to_production_standards is not True,
    )


_QA_BANNER = (
    b'<div role="banner" aria-label="QA environment" style="position:sticky;top:0;'
    b'z-index:2147483647;box-sizing:border-box;width:100%;padding:8px;'
    b'background:#512079;color:white;text-align:center;font:16px/1.4 sans-serif">'
    b'<strong>QA</strong> - Data is synthetic and payments are simulated.</div>'
)


def _label_qa_page(body: bytes) -> bytes:
    title = re.search(rb"<title\b[^>]*>", body, re.I)
    if not title:
        return body
    if not re.match(rb"\s*QA\b", body[title.end():], re.I):
        body = body[:title.end()] + b"QA | " + body[title.end():]
    # Some error documents omit the optional body tag.
    tag = re.search(rb"<body\b[^>]*>", body, re.I)
    if tag:
        index = tag.end()
    else:
        main = re.search(rb"<main\b", body, re.I)
        if not main:
            return body
        index = main.start()
    return body[:index] + _QA_BANNER + body[index:]


def _deployment(app: ASGIApp, *, qa=False) -> ASGIApp:
    async def mounted(scope: Scope, receive: Receive, send: Send) -> None:
        # Let the child install its own router. Both deployments use the same
        # route names, so resolving against the parent would pick the first.
        local = dict(scope, app_root_path=scope["root_path"])
        local.pop("router", None)
        if scope["type"] != "http":
            await app(local, receive, send)
            return

        headers = Headers(scope=scope)
        private = "cookie" in headers or "authorization" in headers

        html = None

        async def protect_response(message):
            nonlocal html
            if message["type"] == "http.response.start":
                response = MutableHeaders(scope=message)
                if private or "set-cookie" in response or "/auth/" in scope["path"]:
                    response["cache-control"] = "private, no-store"
                if (qa and scope["method"] == "GET"
                        and response.get("content-type", "").split(";")[0] == "text/html"
                        and "content-encoding" not in response and message["status"] != 206):
                    html = bytearray()
                    for key in ("content-length", "etag", "content-md5", "accept-ranges"):
                        if key in response:
                            del response[key]
            elif html is not None and message["type"] == "http.response.body":
                html.extend(message.get("body", b""))
                if message.get("more_body"):
                    return
                message = dict(message, body=_label_qa_page(bytes(html)))
            await send(message)

        await app(local, receive, protect_response)

    return mounted


class _UADIngress:
    """Validate the UAD origin before dispatch, leaving website paths alone."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and scope["path"].split("/", 2)[1] in ("uad", "uad-qa"):
            hosts = Headers(scope=scope).getlist("host")
            secure = scope["scheme"] in ("https", "wss")
            port = "443" if secure else "80"
            if len(hosts) != 1 or hosts[0].lower() not in (_PUBLIC_HOST, f"{_PUBLIC_HOST}:{port}"):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await PlainTextResponse("Unapproved host", status_code=421)(scope, receive, send)
                return
            if scope["scheme"] == "http":
                target = URL(scope=scope).replace(scheme="https", netloc=_PUBLIC_HOST)
                await RedirectResponse(target, status_code=308)(scope, receive, send)
                return
        await self.app(scope, receive, send)


async def _canonical_base(request: Request) -> RedirectResponse:
    """Add the trailing slash on the same origin, retaining the query string."""
    path = request.url.path + "/"
    if request.url.query:
        path += "?" + request.url.query
    return RedirectResponse(path, status_code=308)


def create_router(*, production: ASGIApp, qa: ASGIApp, website: ASGIApp) -> Router:
    """Mount by complete segment and leave unrelated paths to the website."""
    return Router(middleware=[Middleware(_UADIngress)], routes=[
        Route("/uad", _canonical_base),
        Mount("/uad", app=_deployment(production)),
        Route("/uad-qa", _canonical_base),
        Mount("/uad-qa", app=_deployment(qa, qa=True)),
        Mount("/", app=website),
    ])
