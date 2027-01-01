"""IS-8R3S1: Shared deployments disable core files at startup (ADR-0024).

The portable test models the Linux resource API in a disposable interpreter.
The native test reads the real Linux process limit. Neither triggers a crash.
"""

import asyncio
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType

import pytest
from cryptography.fernet import Fernet


ROOT = Path(__file__).resolve().parents[2]


class SimulatedResource(ModuleType):
    RLIMIT_CORE = 4
    RLIM_INFINITY = -1

    def __init__(self):
        super().__init__("resource")
        self.limits = (self.RLIM_INFINITY, self.RLIM_INFINITY)

    def getrlimit(self, resource):
        assert resource == self.RLIMIT_CORE
        return self.limits

    def setrlimit(self, resource, limits):
        assert resource == self.RLIMIT_CORE
        self.limits = tuple(limits)


def probe(mode):
    sys.path.insert(0, str(ROOT))
    if mode == "simulated":
        resource = SimulatedResource()
        sys.modules["resource"] = resource
    else:
        import resource

    from app import main

    # Use only the test-owned startup configuration, never the host's active
    # GraphDB configuration. The real startup validation still runs.
    main.app.state.startup_configuration_file = Path.cwd() / "startup-configuration.ttl"

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    main.customer_rdf_store.urlopen = available
    original_load = main.load_service_credentials
    observations = []

    def observe_loading(*args, **kwargs):
        observations.append(("before credential loading", resource.getrlimit(resource.RLIMIT_CORE)[0]))
        return original_load(*args, **kwargs)

    main.load_service_credentials = observe_loading

    async def start():
        # Keep Windows event-loop initialization on the real platform.
        original_platform = sys.platform
        if mode == "simulated":
            sys.platform = "linux"
        try:
            async with main.app.router.lifespan_context(main.app):
                observations.append(("when ready", resource.getrlimit(resource.RLIMIT_CORE)[0]))
                assert main.app.debug is False, "Debug mode must be off in shared deployments"
        finally:
            sys.platform = original_platform

    asyncio.run(start())
    assert len(observations) == 2, "Expected one settings load and one successful startup"
    for stage, limit in observations:
        if limit != 0:
            print(f"IS-8R3S1: RLIMIT_CORE was {limit} {stage}, expected zero")
    assert all(limit == 0 for _, limit in observations), "Core-file protection was missing or late"
    print("IS-8R3S1 verified")


def isolated_storage_settings(tmp_path, deployment):
    """Satisfy deployment preflight with distinct, disposable storage targets."""
    root = tmp_path.resolve()
    if deployment == "production":
        inventory = {}
        for name in ("production", "qa"):
            mount = root / name
            mount.mkdir()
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


def run_probe(tmp_path, deployment, mode):
    # Never inherit the developer's credentials or change the pytest process.
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "SYSTEMDRIVE", "COMSPEC",
    }}
    env.update(
        TEMP=str(tmp_path), TMP=str(tmp_path), TMPDIR=str(tmp_path),
        UAD_DEPLOYMENT_ENVIRONMENT=deployment,
        WORKOS_CLIENT_ID="client_dummy_core_limit",
        WORKOS_API_KEY="dummy-core-limit-key",
        WORKOS_COOKIE_PASSWORD=Fernet.generate_key().decode("ascii"),
        WORKOS_REDIRECT_URI="https://uad.example.test/auth/callback",
    )
    env.update(isolated_storage_settings(tmp_path, deployment))
    result = subprocess.run(
        [sys.executable, "-B", "-u", str(Path(__file__).resolve()), mode],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, errors="replace", timeout=60, check=False,
    )
    output = result.stdout + result.stderr
    for key in ("WORKOS_API_KEY", "WORKOS_COOKIE_PASSWORD"):
        output = output.replace(env[key], "[redacted]")
    if result.returncode or "IS-8R3S1 verified" not in result.stdout:
        pytest.fail(f"IS-8R3S1 {deployment} ({mode})\n{output[-1500:]}", pytrace=False)


@pytest.mark.parametrize("deployment", ["staging", "production"])
def test_is_8_r3_s1_shared_startup_disables_core_files(tmp_path, deployment):
    run_probe(tmp_path, deployment, "simulated")


@pytest.mark.skipif(sys.platform != "linux", reason="ADR-0024 native RLIMIT_CORE requires Linux")
@pytest.mark.parametrize("deployment", ["staging", "production"])
def test_is_8_r3_s1_native_linux_core_limit(tmp_path, deployment):
    run_probe(tmp_path, deployment, "native")


if __name__ == "__main__":
    probe(sys.argv[1])
