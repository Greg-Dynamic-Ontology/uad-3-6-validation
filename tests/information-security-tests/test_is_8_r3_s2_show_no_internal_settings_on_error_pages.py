"""IS-8R3S2: Shared deployments return safe, traceable unexpected errors."""

from io import BytesIO, StringIO
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from cryptography.fernet import Fernet
import pytest


ROOT = Path(__file__).resolve().parents[2]
PATHS = {"/login": "text/html", "/account/context": "application/json"}


def diagnostic_id(response):
    for header in ("X-Diagnostic-ID", "X-Request-ID", "X-Correlation-ID"):
        if response.headers.get(header):
            return response.headers[header]
    try:
        body = response.json()
    except ValueError:
        # Allow a customer-visible reference in HTML or plain text.
        text = re.sub(r"<[^>]*>", "", response.text)
        match = re.search(
            r"(?:diagnostic|request|correlation|incident|reference)"
            r"(?:[ _-]*(?:id|number|code))?\s*[:=#]?\s*([A-Za-z0-9_-]+)",
            text, re.IGNORECASE,
        )
        return match.group(1) if match else None
    if isinstance(body, dict):
        for obj in (body, body.get("detail"), body.get("error")):
            if isinstance(obj, dict):
                for key in ("diagnostic_id", "request_id", "correlation_id"):
                    if obj.get(key):
                        return obj[key]
    return None


def probe():
    sys.path.insert(0, str(ROOT))
    from fastapi.testclient import TestClient
    from app import main

    # Keep the real startup preflight, but use only the probe's disposable
    # GraphDB configuration, consistent with its synthetic storage inventory.
    main.app.state.startup_configuration_file = Path.cwd() / "startup-configuration.ttl"

    settings = {
        "WORKOS_CLIENT_ID": "client_dummy_" + uuid4().hex,
        "WORKOS_API_KEY": "dummy-key-" + uuid4().hex,
        "WORKOS_COOKIE_PASSWORD": Fernet.generate_key().decode("ascii"),
        "WORKOS_REDIRECT_URI": "https://internal.example.test/auth/callback",
        "UAD_PAYMENT_PROVIDER_API_KEY": "dummy-payment-" + uuid4().hex,
        "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET": "dummy-signature-" + uuid4().hex,
        "UAD_PAYMENT_MERCHANT_ACCOUNT_ID": "merchant-" + uuid4().hex,
        "UAD_PAYMENT_ENVIRONMENT": "sandbox",
    }
    os.environ.update(settings)
    internal = "private-state-" + uuid4().hex
    cookie = "dummy-session-" + uuid4().hex
    calls = []

    def fail_workos(*args, **kwargs):
        calls.append(True)
        raise RuntimeError(f"{internal} {settings!r} {cookie}")

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    # Isolate the OS-only R3S1 prerequisite. Keep the shared deployment
    # setting, real application lifespan, middleware and exception handling.
    main._protect_shared_process = lambda: None
    main.customer_rdf_store.urlopen = available
    main.WorkOSClient = fail_workos

    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.INFO)
    forbidden = [
        *settings.keys(), *settings.values(), internal, cookie,
        "Traceback (most recent call last)", "RuntimeError", "fail_workos",
        "ServiceCredentials(", str(ROOT), "customer_validation_entry.py",
    ]
    findings = {}
    seen = set()
    with TestClient(main.app, raise_server_exceptions=False, follow_redirects=False) as client:
        for path, accept in PATHS.items():
            issues = []
            client.cookies.clear()
            if path == "/account/context":
                client.cookies.set(main.SESSION_COOKIE_NAME, cookie)
            before = len(calls)
            stream.seek(0)
            stream.truncate()
            response = client.get(path, headers={"Accept": accept})
            if len(calls) != before + 1:
                issues.append("SETUP: injected exception was not reached exactly once")
            if not 500 <= response.status_code < 600:
                issues.append(f"expected a server error, got HTTP {response.status_code}")
            visible = response.text + "\n" + str(response.headers)
            try:
                visible += json.dumps(response.json(), ensure_ascii=False).replace("\\\\", "\\")
            except ValueError:
                pass
            if any(value in visible for value in forbidden):
                issues.append("response revealed settings, credentials or internal state")
            token = diagnostic_id(response)
            if not token:
                issues.append("missing diagnostic identifier")
            elif not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", token):
                issues.append("unsafe diagnostic identifier")
            else:
                if token in seen:
                    issues.append("diagnostic identifier reused across failures")
                seen.add(token)
                if token not in stream.getvalue():
                    issues.append("diagnostic identifier missing from the corresponding log")
            findings[path] = issues
    # Never include raw responses, logs, exception strings or identifiers.
    print("IS8_RESULT " + json.dumps(findings))


def isolated_storage_settings(tmp_path, deployment):
    """Use distinct test-owned storage targets, stable across child restarts."""
    root = tmp_path.resolve()
    if deployment == "production":
        inventory = {}
        for name in ("production", "qa"):
            mount = root / name
            mount.mkdir(exist_ok=True)
            inventory[name] = {
                "volume_id": f"synthetic-{name}-sqlite-volume",
                "mount_path": str(mount),
                "sqlite_path": str(mount / "isolated.sqlite3"),
                "repository_url": (
                    f"http://{name}-graphdb.example.test:7200/repositories/synthetic-{name}"
                ),
            }
        target = inventory[deployment]
        endpoint = target["repository_url"].rsplit("/repositories/", 1)[0]
        settings = {
            "UAD_RAILWAY_STORAGE_INVENTORY": json.dumps(inventory),
            "UAD_GRAPHDB_REPOSITORY_URL": target["repository_url"],
            "UAD_CUSTOMER_STORE": target["sqlite_path"],
        }
    else:
        # Staging retains its existing non-Railway startup path. Supplying a
        # Railway inventory for staging would incorrectly trigger preflight.
        endpoint = "http://staging-graphdb.example.test:7200"
        settings = {"UAD_CUSTOMER_STORE": str(root / "isolated.sqlite3")}

    # A disposable RDF configuration agrees with the selected storage binding.
    # The child still parses it and validates the endpoint before the HTTP stub.
    (root / "startup-configuration.ttl").write_text(
        '@prefix cfg: <https://dynamicontology.com/uad36/configuration#> .\n'
        '[] a cfg:ApplicationConfiguration ;\n'
        f'    cfg:graphdbEndpoint <{endpoint}> ;\n'
        '    cfg:graphdbStartupTimeoutSeconds 1 ;\n'
        '    cfg:graphdbStartupMaxAttempts 1 .\n',
        encoding="utf-8",
    )
    return settings


@pytest.fixture(scope="module", params=["staging", "production"])
def error_evidence(request, tmp_path_factory):
    folder = tmp_path_factory.mktemp("is8-errors")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "SYSTEMDRIVE", "COMSPEC",
    }}
    env.update(
        TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder),
        UAD_DEPLOYMENT_ENVIRONMENT=request.param,
    )
    env.update(isolated_storage_settings(folder, request.param))
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve())],
        cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, errors="replace", timeout=60, check=False,
    )
    if result.returncode:
        pytest.fail(f"IS-8R3S2: isolated probe exited with {result.returncode}", pytrace=False)
    rows = [line.removeprefix("IS8_RESULT ") for line in result.stdout.splitlines()
            if line.startswith("IS8_RESULT ")]
    assert len(rows) == 1, "Expected one sanitized evidence record"
    return json.loads(rows[0])


@pytest.mark.parametrize("path", list(PATHS), ids=["browser-login", "account-api"])
def test_is_8_r3_s2_show_no_internal_settings_on_error_pages(error_evidence, path):
    issues = error_evidence[path]
    assert not issues, f"IS-8R3S2 {path}: " + ", ".join(issues)


if __name__ == "__main__":
    probe()
