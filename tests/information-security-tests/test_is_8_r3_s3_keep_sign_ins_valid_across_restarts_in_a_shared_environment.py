"""IS-8R3S3. Exercise real UAD startup and cookie handling across processes."""
import json
import os
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[2]


def probe(stage):
    sys.path.insert(0, str(ROOT))
    from fastapi.testclient import TestClient
    from workos.session import unseal_data
    from app import main
    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.services.customer_accounts import CustomerAccountRole

    # Keep the real startup preflight, but use only the probe's disposable
    # GraphDB configuration, consistent with its synthetic storage inventory.
    main.app.state.startup_configuration_file = Path.cwd() / "startup-configuration.ttl"

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    # GraphDB and OS dump protection have separate integration tests.
    main.customer_rdf_store.urlopen = available
    main._protect_shared_process = lambda: None
    main.WorkOSClient = Mock()
    manager = main.WorkOSClient.return_value.user_management

    def exchange(*, code):
        assert stage == "issue" and code == "synthetic"
        return SimpleNamespace(
            user=SimpleNamespace(to_dict=lambda: {"id": "identity"}),
            access_token=str(int(time.time()) + 600),
            refresh_token="synthetic-refresh", impersonator=None,
        )

    def load(*, session_data, cookie_password):
        # Only the provider's token check is simulated. Recover identity
        # from the actual sealed cookie, never from a hardcoded login.
        def authenticate():
            data = unseal_data(session_data, cookie_password)
            return SimpleNamespace(
                authenticated=int(data["access_token"]) > time.time(),
                user=data["user"],
            )
        return SimpleNamespace(authenticate=authenticate)

    manager.authenticate_with_code.side_effect = exchange
    manager.load_sealed_session.side_effect = load
    cookie = sys.stdin.read()
    with TestClient(main.app, base_url="https://testserver", follow_redirects=False) as client:
        name = main.SESSION_COOKIE_NAME
        if stage == "issue":
            store = CustomerValidationStore()
            assert store.path == Path(os.environ["UAD_CUSTOMER_STORE"]).resolve()
            with store.connection() as db:
                db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                           ("admin", "identity", "IS8 Admin", "12025550123", 1))
                db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                           ("is8-account", "IS8 Test", 1))
                db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                           ("is8-account", "admin", CustomerAccountRole.BILLING_ADMINISTRATOR.value, 1))
            response = client.get("/auth/callback?code=synthetic")
            assert response.status_code == 303, "callback failed"
            manager.authenticate_with_code.assert_called_once()
            cookie = response.cookies.get(name)
            assert cookie, "callback issued no cookie"
        else:
            assert cookie
            client.cookies.set(name, cookie)

        if stage == "missing":
            assert not client.app_state["service_credentials"].get("WORKOS_COOKIE_PASSWORD")
            for url in ("/account/context", "/login", "/auth/callback?code=synthetic"):
                response = client.get(url)
                assert response.status_code == 503, f"{url} returned {response.status_code}"
                assert not response.cookies.get(name), "unexpected session issued"
            main.WorkOSClient.assert_not_called()
        else:
            response = client.get("/account/context")
            expected = 401 if stage == "different" else 200
            assert response.status_code == expected, f"context returned {response.status_code}"
            manager.load_sealed_session.assert_called_once()
            if expected == 200:
                context = response.json()
                assert context["user_account_id"] == "admin"
                assert [a["customer_account_id"] for a in context["accounts"]] == ["is8-account"]
        if stage != "issue":
            manager.authenticate_with_code.assert_not_called()
    return cookie if stage == "issue" else "ok"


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


def run_process(directory, deployment, stage, key, cookie=""):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "SYSTEMDRIVE", "COMSPEC",
    }}
    env.update(
        TEMP=str(directory), TMP=str(directory), TMPDIR=str(directory),
        UAD_DEPLOYMENT_ENVIRONMENT=deployment,
        WORKOS_CLIENT_ID="client_dummy", WORKOS_API_KEY="dummy-api",
        WORKOS_REDIRECT_URI="https://testserver/auth/callback",
        UAD_PAYMENT_ENVIRONMENT="sandbox",
        UAD_PAYMENT_MERCHANT_ACCOUNT_ID="dummy-merchant",
        UAD_PAYMENT_PROVIDER_API_KEY="dummy-provider",
        UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET="dummy-signing",
    )
    # Every issue/restore process receives the same database and inventory.
    env.update(isolated_storage_settings(directory, deployment))
    if key is not None:
        env["WORKOS_COOKIE_PASSWORD"] = key
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), stage],
        cwd=directory, env=env, input=cookie, capture_output=True,
        text=True, errors="replace", timeout=45,
    )
    if result.returncode:
        # Report the failing line without dumping captured credentials or cookies.
        frames = [line for line in result.stderr.splitlines()
                  if Path(__file__).name in line and ", line " in line]
        pytest.fail(f"IS-8R3S3 {deployment}/{stage} failed at {frames[-1:]}", pytrace=False)
    prefix = "IS8_RESULT="
    values = [line[len(prefix):] for line in result.stdout.splitlines() if line.startswith(prefix)]
    assert len(values) == 1 and values[0], "missing child result"
    return values[0]


@pytest.fixture(scope="module", params=["staging", "production"])
def signed_in(request, tmp_path_factory):
    directory = tmp_path_factory.mktemp(request.param)
    key = Fernet.generate_key().decode("ascii")
    cookie = run_process(directory, request.param, "issue", key)
    return directory, request.param, key, cookie


@pytest.mark.parametrize("stage", ["same", "different", "missing"])
def test_is_8_r3_s3_keep_sign_ins_valid_across_restarts(signed_in, stage):
    directory, deployment, key, cookie = signed_in
    if stage == "different":
        key = Fernet.generate_key().decode("ascii")
    elif stage == "missing":
        key = None
    assert run_process(directory, deployment, stage, key, cookie) == "ok"


if __name__ == "__main__":
    print("IS8_RESULT=" + probe(sys.argv[1]))
