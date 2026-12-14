"""IS-8R2S2: Remove startup secrets before other work can inherit them."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

import pytest
from cryptography.fernet import Fernet


ROOT = Path(__file__).resolve().parents[2]
SECRET_NAMES = (
    "WORKOS_API_KEY",
    "WORKOS_COOKIE_PASSWORD",
    "UAD_PAYMENT_PROVIDER_API_KEY",
    "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET",
)
CONTROL = "IS8_INHERITANCE_CONTROL"


def exposed_names(fingerprints):
    """Detect retained keys and values copied under a different name."""
    present = {sha256(value.encode("utf-8")).hexdigest() for value in os.environ.values()}
    return [name for name in SECRET_NAMES
            if name in os.environ or fingerprints[name] in present]


def check_child(fingerprints):
    # Deliberately omit env= so the OS supplies the actual inherited environment.
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "child"],
        input=json.dumps(fingerprints), capture_output=True, text=True,
        timeout=15, check=False,
    )
    if result.returncode:
        raise RuntimeError("The inheritance control process failed")
    return json.loads(result.stdout)


def observe_startup():
    sys.path.insert(0, str(ROOT))
    expected = {name: os.environ[name] for name in SECRET_NAMES}
    fingerprints = {k: sha256(v.encode("utf-8")).hexdigest() for k, v in expected.items()}

    from fastapi.testclient import TestClient
    from app import main

    original_loader = main.load_service_credentials
    evidence = {}

    def observe_load(*args, **kwargs):
        credentials = original_loader(*args, **kwargs)
        for name, value in expected.items():
            if credentials.get(name) != value:
                raise AssertionError(f"Startup lost the in-memory value of {name}")
        evidence["after loading"] = {
            "process": exposed_names(fingerprints),
            "child": check_child(fingerprints),
        }
        return credentials

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    main.load_service_credentials = observe_load
    main.customer_rdf_store.urlopen = available
    with TestClient(main.app):
        assert "after loading" in evidence, "Startup did not invoke the credential loader"
        evidence["when ready"] = {
            "process": exposed_names(fingerprints),
            "child": check_child(fingerprints),
        }
    print("IS8_RESULT " + json.dumps(evidence))


@pytest.fixture(scope="module")
def startup_evidence(tmp_path_factory):
    folder = tmp_path_factory.mktemp("is8-r2-s2")
    environment = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "SYSTEMDRIVE", "COMSPEC",
    }}
    environment.update(
        TEMP=str(folder), TMP=str(folder),
        UAD_CUSTOMER_STORE=str(folder / "isolated.sqlite3"),
        WORKOS_CLIENT_ID="client_dummy_is8",
        WORKOS_REDIRECT_URI="http://localhost:4000/auth/callback",
        UAD_PAYMENT_ENVIRONMENT="sandbox",
        UAD_PAYMENT_MERCHANT_ACCOUNT_ID="dummy-is8-merchant",
    )
    environment[CONTROL] = "ordinary-variable"
    for name in SECRET_NAMES:
        environment[name] = secrets.token_urlsafe(32)
    environment["WORKOS_COOKIE_PASSWORD"] = Fernet.generate_key().decode("ascii")

    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "startup"],
        env=environment, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, errors="replace", timeout=60, check=False,
    )
    output = result.stdout + "\n" + result.stderr
    for name in SECRET_NAMES:
        if environment[name] in output:
            pytest.fail(f"Startup output exposed {name}")
    if result.returncode:
        pytest.fail(f"IS-8R2S2 startup probe failed: {output[-1200:]}")
    records = [line.removeprefix("IS8_RESULT ") for line in result.stdout.splitlines()
               if line.startswith("IS8_RESULT ")]
    assert len(records) == 1
    return json.loads(records[0])


@pytest.mark.parametrize("scope", ["process", "child"], ids=["uad-environment", "child-inheritance"])
def test_is_8_r2_s2_remove_secret_credentials_after_reading(startup_evidence, scope):
    assert set(startup_evidence) == {"after loading", "when ready"}
    leaks = {stage: record[scope] for stage, record in startup_evidence.items()
             if record[scope]}
    assert not leaks, f"IS-8R2S2: {scope} retained startup secrets: {leaks}"


if __name__ == "__main__":
    if sys.argv[1] == "child":
        assert os.environ.get(CONTROL) == "ordinary-variable", "Inheritance control missing"
        print(json.dumps(exposed_names(json.load(sys.stdin))))
    elif sys.argv[1] == "startup":
        observe_startup()
    else:
        raise SystemExit("Unknown probe")
