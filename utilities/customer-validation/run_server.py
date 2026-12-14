"""Launch the local UAD server with WorkOS and sandbox payment settings confined to its process."""

from getpass import GetPassWarning, getpass
import warnings
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from cryptography.fernet import Fernet


def main() -> int:
    environment = os.environ.copy()
    payment_fields = (
        "UAD_PAYMENT_ENVIRONMENT",
        "UAD_PAYMENT_MERCHANT_ACCOUNT_ID",
        "UAD_PAYMENT_PROVIDER_API_KEY",
        "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET",
    )
    prompts = [
        ("WORKOS_CLIENT_ID", "WorkOS test Client ID: ", False),
        ("WORKOS_REDIRECT_URI", "Registered callback URI for this server: ", False),
        ("WORKOS_API_KEY", "WorkOS test API key (hidden): ", True),
    ]
    if any(key in environment for key in payment_fields):
        mode = environment.get("UAD_PAYMENT_ENVIRONMENT", "").strip() or "sandbox"
        if mode != "sandbox":
            print("Local payments require UAD_PAYMENT_ENVIRONMENT=sandbox.", file=sys.stderr)
            return 1
        environment["UAD_PAYMENT_ENVIRONMENT"] = mode
        prompts.extend([
            ("UAD_PAYMENT_MERCHANT_ACCOUNT_ID", "Sandbox merchant account ID: ", False),
            ("UAD_PAYMENT_PROVIDER_API_KEY", "Sandbox payment provider API key (hidden): ", True),
            ("UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET",
             "Sandbox payment notification signing secret (hidden): ", True),
        ])

    for name, prompt, secret in prompts:
        if environment.get(name, "").strip():
            continue
        try:
            if secret:
                # Never fall back to echoed input on an unsupported terminal.
                with warnings.catch_warnings():
                    warnings.simplefilter("error", GetPassWarning)
                    value = getpass(prompt).strip()
            else:
                value = input(prompt).strip()
        except (EOFError, GetPassWarning, OSError, KeyboardInterrupt):
            print(f"Could not read {name} safely. Startup cancelled.", file=sys.stderr)
            return 1
        if not value:
            print(f"{name} is required.", file=sys.stderr)
            return 1
        environment[name] = value

    cookie_password = environment.get("WORKOS_COOKIE_PASSWORD")
    if cookie_password:
        try:
            Fernet(cookie_password.encode("ascii"))
        except (ValueError, UnicodeError):
            print(
                "WORKOS_COOKIE_PASSWORD is not a valid Fernet key. "
                "In this terminal, run: set \"WORKOS_COOKIE_PASSWORD=\" "
                "and then restart this launcher.",
                file=sys.stderr,
            )
            return 1
    else:
        environment["WORKOS_COOKIE_PASSWORD"] = Fernet.generate_key().decode("ascii")

    callback = urlsplit(environment["WORKOS_REDIRECT_URI"])
    if callback.scheme != "http" or callback.hostname not in {"localhost", "127.0.0.1"} or callback.port != 4000 or callback.path != "/auth/callback" or callback.query or callback.fragment:
        print("Use the registered local callback http://localhost:4000/auth/callback (or 127.0.0.1) for this port-4000 launcher.", file=sys.stderr)
        return 1
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    root = Path(__file__).resolve().parents[2]
    print("Starting UAD on port 4000. Local credentials prepared.", flush=True)
    try:
        return subprocess.run(
            [sys.executable, "-B", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "4000"],
            cwd=root, env=environment, check=False,
        ).returncode
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
