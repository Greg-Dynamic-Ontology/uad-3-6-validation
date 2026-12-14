"""IT-76R1S4: Exercise real startup paths with an unavailable GraphDB.

Run on Windows with the project interpreter. Only temporary copies of
launchers select configurations. No live credentials or services are used.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
from textwrap import dedent

import pytest
from rdflib import Graph, Namespace, RDF, URIRef


ROOT = Path(__file__).resolve().parents[1]
SERVER = Path("utilities/customer-validation/run_server.py")
CFG = Namespace("https://dynamicontology.com/uad36/configuration#")

# Every Python process in the isolated launch inherits this hook. Keep
# Uvicorn, FastAPI, the application lifespan and the real gate intact.
HOOK = r"""
import getpass
import asyncio
import urllib.request
from pathlib import Path
from urllib.error import URLError

getpass.getpass = lambda *args, **kwargs: "sk_test_it76_placeholder"

original_open = urllib.request.urlopen

def unavailable(request, *args, **kwargs):
    if getattr(request, "full_url", str(request)).startswith("file:"):
        return original_open(request, *args, **kwargs)
    with Path("requests.txt").open("a", encoding="utf-8") as stream:
        print(request.get_method(), request.full_url, file=stream)
    raise URLError(ConnectionRefusedError("IT-76 simulated outage"))

def prohibit_network(*args, **kwargs):
    Path("unexpected-network").touch()
    raise AssertionError("IT-76: unexpected network or listener")

urllib.request.urlopen = unavailable
asyncio.BaseEventLoop.create_server = prohibit_network
"""


@pytest.mark.parametrize(
    "entry, profile",
    [
        ("uvicorn", "active"),
        ("run_server.py", "active"),
        ("run-app.bat", "developer"),
        ("run-app-dev.bat", "developer"),
        ("run-app-user.bat", "user"),
        ("start-local-server.bat", "active"),
        ("run-workos-server.bat", "active"),
    ],
)
def test_it_76_r1_s4_same_availability_gate(tmp_path, entry, profile):
    """A failed probe must stop the worker and propagate to the caller."""
    assert os.name == "nt", "Run the Windows launcher suite in Local (3)"
    shutil.copytree(ROOT / "app", tmp_path / "app", ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".env", "*.sqlite3"
    ))
    (tmp_path / "site").mkdir()
    (tmp_path / SERVER).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / SERVER, tmp_path / SERVER)
    (tmp_path / "sitecustomize.py").write_text(dedent(HOOK), encoding="utf-8")
    (tmp_path / "config").mkdir()
    for name in ("active", "developer", "user"):
        suffix = "" if name == "active" else "." + name
        filename = f"configuration{suffix}.ttl"
        graph = Graph().parse(ROOT / "config" / filename, format="turtle")
        subject, = graph.subjects(RDF.type, CFG.ApplicationConfiguration)
        graph.set((subject, CFG.graphdbEndpoint, URIRef(f"http://{name}.invalid:7200")))
        graph.serialize(destination=tmp_path / "config" / filename, format="turtle")

    if entry == "uvicorn":
        # Exercise the worker directly, without a persistent reload supervisor.
        command = [sys.executable, "-B", "-m", "uvicorn", "app.main:app"]
    elif entry == "run_server.py":
        command = [sys.executable, "-B", str(SERVER)]
    else:
        for filename in {entry, "run-app-dev.bat"}:
            batch = (ROOT / filename).read_text(encoding="utf-8-sig")
            # Rebase machine-specific paths only, preserving calls, environment
            # selection, pauses and exit-code handling in the batch programs.
            batch = batch.replace(
                r"cd /d C:\Users\grego\projects\uad-3-6-validation",
                'cd /d "%~dp0"',
            )
            batch = batch.replace(r'".venv\Scripts\python.exe"', r".venv\Scripts\python.exe")
            batch = batch.replace(r".venv\Scripts\python.exe", '"'+sys.executable+'"')
            (tmp_path / filename).write_text(batch, encoding="utf-8")
        command = [os.environ["COMSPEC"], "/d", "/c", entry]

    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "TEMP", "TMP",
        "SYSTEMDRIVE", "LOCALAPPDATA", "USERPROFILE",
    }}
    env.update(
        PYTHONPATH=str(tmp_path),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        WORKOS_CLIENT_ID="client_it76_placeholder",
        WORKOS_API_KEY="sk_test_it76_placeholder",
        WORKOS_REDIRECT_URI="http://localhost:4000/auth/callback",
    )
    result = subprocess.run(
        command, cwd=tmp_path, env=env, input="client_it76_placeholder\n\n",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        errors="replace", timeout=45, check=False,
    )
    output = result.stdout
    evidence = tmp_path / "requests.txt"
    assert evidence.exists(), f"{entry}: no GraphDB probe recorded\n{output}"
    endpoint = f"http://{profile}.invalid:7200"
    assert evidence.read_text(encoding="utf-8").splitlines() == [
        f"GET {endpoint}/repositories"
    ], f"{entry}: expected one probe of the selected service"
    assert f"GraphDB availability check failed at {endpoint}: connection failed" in output
    assert "Application startup failed" in output
    assert "Application startup complete" not in output
    assert "GraphDB availability verified" not in output
    assert not (tmp_path / "unexpected-network").exists()
    assert result.returncode != 0, (
        f"IT-76R1S4: {entry} reported success after the GraphDB gate rejected startup"
    )
