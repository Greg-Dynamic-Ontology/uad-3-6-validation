"""IS-8R2S3: ADR-0024 requires one environment reader for service secrets."""

import ast
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

from cryptography.fernet import Fernet


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
LOADER = APP / "core" / "service_credentials.py"
SECRETS = {
    "WORKOS_API_KEY", "WORKOS_COOKIE_PASSWORD",
    "UAD_PAYMENT_PROVIDER_API_KEY", "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET",
}


def unsafe_reads(source):
    """Inspect OS imports, including aliases, direct reads and bulk copies."""
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree)
               for child in ast.iter_child_nodes(parent)}
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name == "os":
                    names[item.asname or "os"] = "os"
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            for item in node.names:
                names[item.asname or item.name] = "os." + item.name

    def qualified(node):
        if isinstance(node, ast.Name):
            return names.get(node.id, "")
        if isinstance(node, ast.Attribute):
            return qualified(node.value) + "." + node.attr
        return ""

    def nonsecret(key):
        if isinstance(key, ast.Constant) and isinstance(key.value, (str, bytes)):
            return os.fsdecode(key.value).upper() not in SECRETS
        # A loop over fixed non-secret names is used by the invitation policy.
        if isinstance(key, ast.Name):
            parent = parents[key]
            while parent in parents:
                if (isinstance(parent, ast.For) and isinstance(parent.target, ast.Name)
                        and parent.target.id == key.id):
                    return isinstance(parent.iter, (ast.Tuple, ast.List)) and all(
                        isinstance(item, ast.Constant) and nonsecret(item)
                        for item in parent.iter.elts
                    )
                parent = parents[parent]
        return False

    for node in ast.walk(tree):
        if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
            continue
        name = qualified(node)
        parent = parents[node]
        key = None
        if name in {"os.environ", "os.environb"}:
            if isinstance(parent, ast.Subscript) and parent.value is node:
                if isinstance(parent.ctx, ast.Store):
                    continue
                key = parent.slice
            elif isinstance(parent, ast.Attribute) and parent.attr in {
                "get", "pop", "setdefault", "__getitem__", "__contains__"
            }:
                call = parents[parent]
                if isinstance(call, ast.Call) and call.args:
                    key = call.args[0]
            elif isinstance(parent, ast.Compare) and parent.comparators == [node]:
                key = parent.left
        elif name in {"os.getenv", "os.getenvb"}:
            if isinstance(parent, ast.Call) and parent.args:
                key = parent.args[0]
        else:
            continue
        # An unresolved key or an environment copy requires review.
        if not nonsecret(key):
            yield node.lineno


def test_is_8_r2_s3_only_loader_reads_secret_settings():
    # Scan importable module paths, excluding unpacked historical deliveries
    # in directories such as app/is-2-r2-s1/ that are not package names.
    paths = sorted(
        path for path in APP.rglob("*.py")
        if all(part.isidentifier() for part in path.relative_to(APP).with_suffix("").parts)
    )
    assert LOADER in paths and APP / "main.py" in paths
    violations = [
        f"{path.relative_to(ROOT)}:{line}"
        for path in paths if path != LOADER
        for line in unsafe_reads(path.read_text(encoding="utf-8-sig"))
    ]
    assert not violations, (
        "IS-8R2S3: secret or unbounded environment access outside the loader: "
        + ", ".join(violations)
    )


def check_requests():
    sys.path.insert(0, str(ROOT))
    expected = {key: os.environ[key] for key in SECRETS}
    from fastapi.testclient import TestClient
    from app import main
    from app.api import customer_validation_entry as entry
    from app.core.service_credentials import ServiceCredentials

    def graphdb(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    main.customer_rdf_store.urlopen = graphdb
    workos = Mock()
    main.WorkOSClient = workos
    manager = workos.return_value.user_management
    manager.get_authorization_url.return_value = "https://login.example.test/"
    manager.load_sealed_session.return_value.authenticate.return_value.authenticated = False
    provider = Mock(notification_header="Payment-Signature", merchant_environment="sandbox", merchant_account_id="dummy-merchant")
    provider.verify_notification.side_effect = ValueError("invalid test signature")
    entry._checkout_provider = provider

    with TestClient(main.app, follow_redirects=False) as client:
        # Observe the real settings object and environment without supplying
        # any replacement result. Even a swallowed fallback read is recorded.
        reads = set()
        unexpected = set()
        original_get = ServiceCredentials.get
        original_item = ServiceCredentials.__getitem__
        env_class = type(os.environ)
        env_item = env_class.__getitem__

        def observe(key, value):
            if key in expected and value == expected[key]:
                reads.add(key)
            return value

        def environment_item(self, key):
            if isinstance(key, (str, bytes)) and os.fsdecode(key).upper() in SECRETS:
                unexpected.add(os.fsdecode(key).upper())
            return env_item(self, key)

        ServiceCredentials.get = lambda self, name, default=None: observe(
            name, original_get(self, name, default)
        )
        ServiceCredentials.__getitem__ = lambda self, name: observe(name, original_item(self, name))
        env_class.__getitem__ = environment_item
        try:
            assert client.get("/login").status_code == 303
            assert workos.call_args.kwargs["api_key"] == expected["WORKOS_API_KEY"]
            client.cookies.set(main.SESSION_COOKIE_NAME, "dummy-session")
            assert client.get("/account/context").status_code == 401
            assert manager.load_sealed_session.call_args.kwargs["cookie_password"] == expected[
                "WORKOS_COOKIE_PASSWORD"
            ]
            result = client.post("/payment-notifications", content=b"{}",
                                 headers={"Payment-Signature": "dummy-signature"})
            assert result.status_code == 401
            assert provider.verify_notification.call_count == 1
        finally:
            env_class.__getitem__ = env_item
            ServiceCredentials.get = original_get
            ServiceCredentials.__getitem__ = original_item
        assert not unexpected, f"Request-time environment reads: {sorted(unexpected)}"
        assert reads == SECRETS, f"Missing in-memory reads: {sorted(SECRETS - reads)}"


def test_is_8_r2_s3_requests_use_in_memory_settings(tmp_path):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "SYSTEMDRIVE", "COMSPEC",
    }}
    env.update(
        TEMP=str(tmp_path), TMP=str(tmp_path),
        UAD_CUSTOMER_STORE=str(tmp_path / "isolated.sqlite3"),
        WORKOS_CLIENT_ID="client_dummy", WORKOS_API_KEY="dummy-workos",
        WORKOS_COOKIE_PASSWORD=Fernet.generate_key().decode("ascii"),
        WORKOS_REDIRECT_URI="http://localhost:4000/auth/callback",
        UAD_PAYMENT_ENVIRONMENT="sandbox",
        UAD_PAYMENT_MERCHANT_ACCOUNT_ID="dummy-merchant",
        UAD_PAYMENT_PROVIDER_API_KEY="dummy-provider",
        UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET="dummy-signing",
    )
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve())],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, errors="replace", timeout=60, check=False,
    )
    output = result.stdout + result.stderr
    for key in SECRETS:
        output = output.replace(env[key], "[redacted]")
    assert result.returncode == 0, output[-1400:]


if __name__ == "__main__":
    check_requests()
