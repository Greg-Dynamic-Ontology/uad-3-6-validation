"""IS-4R2S2: real secrets stay out of tracked files.

Scenario (features/information-security/IS-4-...feature, @IS-4R2S2):
  When a payment environment is configured
  Then privileged secrets are obtained through an approved protected mechanism
  And real secrets are not embedded in tracked source, feature files, fixtures, or setup files
  And access is limited to authorized operators and required service identities

References IS-4R2S1, IT-78 and ADR-0023. The feature selects no
secret-management product, so this test covers only the second Then, which
can be checked in the repository itself:

  * Sensitive file types named by the project's working agreements
    (C:\\Users\\grego\\projects\\CLAUDE.md, "Sensitive files"): .env,
    .env.*, *.pem and *.key. None may be tracked, and Git must ignore all
    four patterns so such a file cannot be added by accident.
  * No tracked text file contains a value in a real provider-secret format:
    sk_/rk_ live or test keys, whsec_ webhook signing secrets, private-key
    blocks, AWS access keys, or a WORKOS_API_KEY / WORKOS_COOKIE_PASSWORD
    assignment. Documented placeholders (your..., example, xxxx, <...>,
    changeme, replace, dummy, placeholder) are allowed.

Expected results (stated here, not taken from the code's output):
  * git ls-files lists no file named .env, .env.<anything>, *.pem or *.key.
  * git check-ignore reports each of .env, .env.production, .env.local,
    provider-signing.pem and provider-api.key as ignored.
  * The scan finds no real-format secret. Failures report file, line and
    pattern name only, never the matched value.

This test never opens a .env, .env.*, .pem or .key file. It runs read-only
Git commands in the project checkout and reads tracked text files only.

Decisions deliberately left open (need Greg's decision, likely an ADR):
which protected mechanism supplies privileged secrets, how UAD loads them
when a payment environment is configured, and how access is limited to
authorized operators and service identities. Git history is not scanned.
"""

from pathlib import Path, PurePosixPath
import re
import subprocess


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SENSITIVE_PROBES = (".env", ".env.production", ".env.local",
                    "provider-signing.pem", "provider-api.key")
SECRET_FORMATS = {
    "provider secret key": re.compile(r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,}"),
    "webhook signing secret": re.compile(r"\bwhsec_[0-9A-Za-z]{16,}"),
    "private key block": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |)PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "WorkOS secret assignment": re.compile(
        r"WORKOS_(?:API_KEY|COOKIE_PASSWORD)\s*[=:]\s*['\"]?([A-Za-z0-9_\-]{20,})"),
}
PLACEHOLDER = re.compile(
    r"your|example|x{4,}|<|placeholder|changeme|change[_-]?me|replace|dummy", re.IGNORECASE,
)


def _git(*arguments):
    return subprocess.run(
        ["git", *arguments], cwd=PROJECT_ROOT, capture_output=True, timeout=120,
    )


def _is_sensitive_name(path):
    name = PurePosixPath(path).name
    return name == ".env" or name.startswith(".env.") or name.endswith((".pem", ".key"))


def test_is_4_r2_s2_obtain_secrets_through_approved_protected_configuration():
    listed = _git("ls-files", "-z")
    assert listed.returncode == 0, "SETUP: the project must be a Git checkout."
    tracked = [path for path in listed.stdout.decode("utf-8").split("\0") if path]
    assert tracked, "SETUP: tracked files must be listed."

    # Real secrets are not embedded in tracked files: no sensitive file types.
    tracked_sensitive = sorted(path for path in tracked if _is_sensitive_name(path))
    assert tracked_sensitive == [], (
        f"IS-4R2S2: secret-bearing file types must not be tracked: {tracked_sensitive}"
    )

    # Git refuses such files by default.
    not_ignored = [probe for probe in SENSITIVE_PROBES
                   if _git("check-ignore", "-q", "--no-index", probe).returncode != 0]
    assert not_ignored == [], (
        "IS-4R2S2: .gitignore must exclude .env, .env.*, *.pem and *.key; "
        f"not ignored: {not_ignored}"
    )

    # No real-format secret in tracked text files. Report location only.
    findings = []
    for path in tracked:
        try:
            text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for name, pattern in SECRET_FORMATS.items():
            for match in pattern.finditer(text):
                value = match.group(match.lastindex or 0)
                if PLACEHOLDER.search(value):
                    continue
                line = text.count("\n", 0, match.start()) + 1
                findings.append(f"{path}:{line}: {name}")
    assert findings == [], (
        "IS-4R2S2: tracked files must not embed real secrets; found "
        f"{len(findings)} (values withheld): {findings[:20]}"
    )
