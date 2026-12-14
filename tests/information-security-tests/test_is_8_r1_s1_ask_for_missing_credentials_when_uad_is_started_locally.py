"""IS-8R1S1: Local credential prompting and reuse under ADR-0024."""

import builtins
from contextlib import redirect_stderr, redirect_stdout
import getpass
import io
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet


ROOT = Path(__file__).resolve().parents[2]
SERVER = Path("utilities/customer-validation/run_server.py")
CLIENT = "WORKOS_CLIENT_ID"
WORKOS = "WORKOS_API_KEY"
COOKIE = "WORKOS_COOKIE_PASSWORD"
API = "UAD_PAYMENT_PROVIDER_API_KEY"
SIGNING = "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET"
MERCHANT = "UAD_PAYMENT_MERCHANT_ACCOUNT_ID"
MODE = "UAD_PAYMENT_ENVIRONMENT"
CALLBACK = "WORKOS_REDIRECT_URI"


def observe_launcher():
    """Run in a disposable interpreter so audit hooks never affect pytest."""
    missing = set(filter(None, os.environ.pop("PROBE_MISSING").split(",")))
    expected = {
        CLIENT: "client_is8_dummy",
        WORKOS: "sk_test_dummy_workos_851",
        COOKIE: os.environ[COOKIE],
        CALLBACK: "http://localhost:4000/auth/callback",
    }
    if MODE in os.environ:
        expected.update({
            MODE: "sandbox",
            MERCHANT: "merchant_dummy_851",
            API: "sk_test_dummy_provider_851",
            SIGNING: "whsec_dummy_notification_851",
        })
    prompts = []
    launches = []
    violations = []
    output = io.StringIO()

    def ask(prompt, hidden):
        text = prompt.lower().replace("_", " ")
        if "signing" in text or "notification" in text or "webhook" in text:
            name = SIGNING
        elif "payment" in text or "provider" in text or "stripe" in text:
            name = API
        elif "client" in text:
            name = CLIENT
        elif "workos" in text and "key" in text:
            name = WORKOS
        else:
            raise AssertionError("IS-8R1S1: unidentified credential prompt")
        assert name in missing, f"IS-8R1S1: asked again for supplied {name}"
        assert name not in prompts, f"Duplicate prompt for {name}"
        assert name == CLIENT or hidden, f"Visible secret prompt for {name}"
        assert not any(value in prompt for value in expected.values() if value != expected[CALLBACK])
        prompts.append(name)
        return expected[name]

    def launch(command, **kwargs):
        assert isinstance(command, list) and "uvicorn" in command and "app.main:app" in command
        assert not kwargs.get("shell")
        assert not any(value in str(command) for value in expected.values())
        launches.append(dict(kwargs["env"]))
        return subprocess.CompletedProcess(command, 0)

    def guard(event, args):
        if event == "open":
            flags = args[2]
            if not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                return
        elif event not in {
            "winreg.SetValue", "winreg.CreateKey", "os.system", "os.spawn",
            "os.exec", "subprocess.Popen", "os.startfile", "socket.connect",
        }:
            return
        violations.append(event)
        raise AssertionError(f"Unexpected persistence or external operation: {event}")

    sys.addaudithook(guard)
    with (
        redirect_stdout(output),
        redirect_stderr(output),
        patch.object(builtins, "input", lambda prompt: ask(prompt, False)),
        patch.object(getpass, "getpass", lambda prompt: ask(prompt, True)),
        patch.object(subprocess, "run", launch),
    ):
        launcher = runpy.run_path(str(SERVER))
        result = launcher["main"]()

    assert not violations
    assert set(prompts) == missing, f"IS-8R1S1: missing prompts for {sorted(missing - set(prompts))}"
    assert result == 0 and len(launches) == 1
    for name, value in expected.items():
        assert launches[0].get(name) == value, f"Wrong handoff for {name}"
        if name not in (MODE, CALLBACK):
            assert value not in output.getvalue(), f"Launcher printed {name}"
    print("IS-8R1S1 probe complete")


@pytest.mark.parametrize(
    "batch, payments, missing",
    [
        pytest.param(False, False, (CLIENT, WORKOS), id="workos-only"),
        pytest.param(False, True, (), id="all-supplied"),
        pytest.param(False, True, (API,), id="missing-provider-key"),
        pytest.param(False, True, (SIGNING,), id="missing-signing-secret"),
        pytest.param(False, True, (CLIENT, WORKOS, API, SIGNING), id="all-prompts"),
        pytest.param(True, True, (), id="developer-batch-preserves-supplied-values"),
    ],
)
def test_is_8_r1_s1_local_credential_prompt(tmp_path, batch, payments, missing):
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "SYSTEMDRIVE",
    }}
    env.update(TEMP=str(tmp_path), TMP=str(tmp_path), PROBE_MISSING=",".join(missing))
    env[CLIENT] = "client_is8_dummy"
    env[WORKOS] = "sk_test_dummy_workos_851"
    env[COOKIE] = Fernet.generate_key().decode("ascii")
    env[CALLBACK] = "http://localhost:4000/auth/callback"
    if payments:
        env[MODE] = "sandbox"
        env[MERCHANT] = "merchant_dummy_851"
        env[API] = "sk_test_dummy_provider_851"
        env[SIGNING] = "whsec_dummy_notification_851"
    for key in missing:
        del env[key]

    (tmp_path / SERVER).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / SERVER, tmp_path / SERVER)
    command = [sys.executable, "-B", str(Path(__file__).resolve())]
    if batch:
        (tmp_path / "config").mkdir()
        (tmp_path / "config/configuration.developer.ttl").write_text("# isolated test\n")
        script = (ROOT / "run-app-dev.bat").read_text(encoding="utf-8-sig")
        script = script.replace(r'".venv\Scripts\python.exe"', f'"{sys.executable}"')
        target = r'-B "utilities\customer-validation\run_server.py"'
        assert script.count(target) == 1
        script = script.replace(target, f'-B "{Path(__file__).resolve()}"')
        (tmp_path / "run-app-dev.bat").write_text(script, encoding="utf-8")
        command = [env["COMSPEC"], "/d", "/c", "run-app-dev.bat"]

    result = subprocess.run(
        command, env=env, cwd=tmp_path, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        errors="replace", timeout=20, check=False,
    )
    for key in (CLIENT, WORKOS, COOKIE, MERCHANT, API, SIGNING):
        if key in env:
            assert env[key] not in result.stdout, f"Launcher output exposed {key}"
    assert result.returncode == 0, result.stdout
    assert "IS-8R1S1 probe complete" in result.stdout


if __name__ == "__main__":
    observe_launcher()
