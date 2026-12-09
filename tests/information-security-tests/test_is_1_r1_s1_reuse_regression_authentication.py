"""IS-1R1S1: reuse authentication with isolated contexts and final cleanup.

Run explicitly with --headed -s after Phase 1 passes and development
credits have been loaded.

The parent test launches an isolated pytest session containing two UI
probes. The probes use the existing live authentication helper.

No application requests submit reports or consume credits.
No authentication state is written to disk.
Only non-sensitive verification evidence is retained as RDF.

This verifies the shared authentication lifecycle. Existing UI tests
that bypass the shared helper still require separate integration work.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest
from rdflib import Graph, Literal, Namespace, RDF, URIRef


# File location:
# <project>/tests/information-security-tests/<this file>
ROOT = Path(__file__).resolve().parents[2]

IS1 = Namespace("https://dynamicontology.com/uad36/testing/is1#")
EVIDENCE = URIRef("urn:uad:test:is-1-r1-s1")


CHILD_PLUGIN = r'''
from pathlib import Path

import pytest
from rdflib import Graph, Literal, Namespace, RDF, URIRef

from tests import it64_live_auth as auth


IS1 = Namespace("https://dynamicontology.com/uad36/testing/is1#")
EVIDENCE = URIRef("urn:uad:test:is-1-r1-s1")

completed = []
interactive_sign_ins = 0
context_closed = []
previous_context = None
original_wait = None


def pytest_sessionstart(session):
    global original_wait

    # A fresh subprocess must not begin with inherited authentication.
    assert auth._SESSION is None
    assert auth._SESSION_KEY is None

    original_wait = auth.wait_for_verified_account

    def observed_wait(page, profile, base):
        global interactive_sign_ins
        interactive_sign_ins += 1
        return original_wait(page, profile, base)

    # Observe genuine hosted sign-in without replacing its behavior.
    auth.wait_for_verified_account = observed_wait


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    # Session fixtures have completed teardown before this hook.
    # Observe cleanup before subprocess exit can conceal retained state.
    graph = Graph()
    graph.bind("is1", IS1)
    graph.add((EVIDENCE, RDF.type, IS1.AuthenticationLifecycleEvidence))
    graph.add((EVIDENCE, IS1.probeExitCode, Literal(int(exitstatus))))
    graph.add((EVIDENCE, IS1.completedProbes, Literal(len(completed))))
    graph.add((EVIDENCE, IS1.interactiveSignIns, Literal(interactive_sign_ins)))
    graph.add((EVIDENCE, IS1.closedContexts, Literal(len(context_closed))))
    graph.add((
        EVIDENCE,
        IS1.authenticationStateDiscarded,
        Literal(auth._SESSION is None and auth._SESSION_KEY is None),
    ))

    graph.serialize(
        destination=str(Path(__file__).with_name("evidence.ttl")),
        format="turtle",
        encoding="utf-8",
    )

    # Do not clear the cache here: doing so would manufacture cleanup.
    auth.wait_for_verified_account = original_wait
'''


CHILD_TESTS = r'''
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

import is1_observer as observer
from tests import it64_live_auth as auth


ROOT = Path(os.environ["UAD_IS1_PROJECT_ROOT"])
BASE = os.environ.get(
    "UAD_IT66_BASE_URL", "http://localhost:4000"
).rstrip("/")
MARKER = "is1_context_isolation_probe"


@pytest.fixture(scope="session")
def profile():
    origin = urlsplit(BASE)
    assert origin.scheme == "http"
    assert origin.hostname in {"localhost", "127.0.0.1"}, (
        "SETUP: use the local development application."
    )

    profile_path = Path(os.environ.get(
        "UAD_IT66_CUSTOMER_PROFILE",
        str(ROOT / "tests/fixtures/it_64/r1/s1/customer-profile.json"),
    )).expanduser().resolve()

    assert profile_path.is_file(), (
        "SETUP: the prepared development customer profile is missing."
    )
    result = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    assert result.get("user_account_id")
    assert result.get("customer_account_id")

    store = Path(os.environ.get(
        "UAD_CUSTOMER_STORE",
        str(ROOT / "data/customer-validation.sqlite3"),
    )).expanduser().resolve()

    assert store.is_file(), (
        "SETUP: use the same customer store as the running application."
    )

    with sqlite3.connect(
        store.as_uri() + "?mode=ro", uri=True
    ) as connection:
        present = connection.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type='table' AND name='cv_credit_lots'"
        ).fetchone()
        assert present, "SETUP: initialize development credit storage."

        quantity = connection.execute(
            "SELECT COALESCE(SUM(remaining), 0) "
            "FROM cv_credit_lots WHERE account_id=?",
            (result["customer_account_id"],),
        ).fetchone()[0]

    assert quantity >= 2, (
        "SETUP: replenish two development credits before this test."
    )
    return result


@pytest.mark.parametrize("probe_number", [1, 2])
def test_authenticated_ui_probe(browser, profile, probe_number):
    cached = auth.session_state(profile, BASE)

    if probe_number == 2:
        assert observer.completed == [1], (
            "The first authenticated probe must complete first."
        )
        assert observer.context_closed == [1], (
            "The first context must be closed before the second starts."
        )
        assert cached.get("cookies") or cached.get("origins"), (
            "IS-1R1S1: no reusable authentication state was retained."
        )

    context = browser.new_context(storage_state=cached)
    context.on(
        "close",
        lambda *_: observer.context_closed.append(probe_number),
    )

    try:
        assert context is not observer.previous_context, (
            "IS-1R1S1: UI tests must receive separate browser contexts."
        )
        observer.previous_context = context
        page = context.new_page()

        health = context.request.get(BASE + "/health", timeout=10000)
        assert health.status == 200, (
            "SETUP: keep the local development application running."
        )

        if probe_number == 1:
            print(
                "\nIS-1R1S1: complete WorkOS sign-in once in this browser. "
                "Use the prepared development customer identity.",
                flush=True,
            )
            auth.sign_in(page, profile, BASE)

            # Capture only after verification of the actual identity.
            auth.remember_session(page, profile, BASE)
        else:
            # Check reuse before a helper can conceal its failure
            # by requesting another manual login.
            response = context.request.get(
                BASE + "/account/context", timeout=30000
            )
            assert response.status == 200, (
                "IS-1R1S1: the second context did not inherit a valid session."
            )
            assert (
                response.json()["user_account_id"]
                == profile["user_account_id"]
            )

            calls_before = observer.interactive_sign_ins
            auth.sign_in(page, profile, BASE)
            assert observer.interactive_sign_ins == calls_before, (
                "IS-1R1S1: a valid reused session requested another sign-in."
            )

        response = context.request.get(
            BASE + "/account/context", timeout=30000
        )
        assert response.status == 200
        identity = response.json()
        assert identity["user_account_id"] == profile["user_account_id"]
        assert any(
            account["customer_account_id"] == profile["customer_account_id"]
            and account["can_validate"]
            for account in identity["accounts"]
        ), "SETUP: the authenticated identity lacks the prepared account."

        page.goto(
            BASE + "/",
            wait_until="domcontentloaded",
            timeout=30000,
        )
        assert urlsplit(page.url).netloc == urlsplit(BASE).netloc

        assert page.evaluate(
            "(key) => localStorage.getItem(key)", MARKER
        ) is None, "IS-1R1S1: local storage leaked between UI tests."

        assert page.evaluate(
            "(key) => sessionStorage.getItem(key)", MARKER
        ) is None, "IS-1R1S1: session storage leaked between UI tests."

        assert not any(
            cookie["name"] == MARKER for cookie in context.cookies()
        ), "IS-1R1S1: test-created cookies leaked between UI tests."

        marker_value = uuid4().hex
        page.evaluate(
            """([key, value]) => {
                localStorage.setItem(key, value);
                sessionStorage.setItem(key, value);
            }""",
            [MARKER, marker_value],
        )
        context.add_cookies([{
            "name": MARKER,
            "value": marker_value,
            "url": BASE,
        }])

        # Dirty this context after the authentication snapshot.
        # The next UI test must not inherit these mutations.
        assert page.evaluate(
            "(key) => localStorage.getItem(key)", MARKER
        ) == marker_value
        assert page.evaluate(
            "(key) => sessionStorage.getItem(key)", MARKER
        ) == marker_value
        assert any(
            cookie["name"] == MARKER
            for cookie in context.cookies()
        )

        observer.completed.append(probe_number)
    finally:
        context.close()
'''


def _literal(graph: Graph, predicate: URIRef):
    values = list(graph.objects(EVIDENCE, predicate))
    assert len(values) == 1, (
        f"IS-1R1S1: missing or ambiguous evidence for {predicate}."
    )
    assert isinstance(values[0], Literal)
    return values[0].toPython()


def test_is_1_r1_s1_reuse_regression_authentication(
    tmp_path: Path,
    pytestconfig: pytest.Config,
) -> None:
    if os.environ.get("UAD_IS1_RUN_LIVE") != "1":
        pytest.skip(
            "Explicit live authentication check: set UAD_IS1_RUN_LIVE=1 "
            "after Phase 1 passes and development credits are loaded."
        )

    assert (ROOT / "pyproject.toml").is_file(), (
        "SETUP: project-root calculation did not locate pyproject.toml."
    )
    assert (ROOT / "regression_phase_runner.py").is_file(), (
        "SETUP: regression_phase_runner.py is missing from the project root."
    )
    assert pytestconfig.getoption("headed", default=False), (
        "SETUP: run this live test with --headed -s."
    )
    assert pytestconfig.getoption("capture") == "no", (
        "SETUP: use -s so the sign-in instructions remain visible."
    )

    from regression_phase_runner import load_manifest

    manifest = load_manifest()
    first = manifest.get("results", {}).get("1", {})
    assert first.get("complete") is True, (
        "SETUP: Phase 1 must have completed."
    )
    assert first.get("exit_code") == 0, (
        "SETUP: Phase 1 must be GREEN."
    )

    (tmp_path / "is1_observer.py").write_text(
        textwrap.dedent(CHILD_PLUGIN),
        encoding="utf-8",
    )
    child_test = tmp_path / "test_is1_ui_probes.py"
    child_test.write_text(
        textwrap.dedent(CHILD_TESTS),
        encoding="utf-8",
    )

    environment = os.environ.copy()
    environment.pop("PYTEST_ADDOPTS", None)
    environment["UAD_IS1_PROJECT_ROOT"] = str(ROOT)
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path), str(ROOT)]
        + (
            [environment["PYTHONPATH"]]
            if environment.get("PYTHONPATH")
            else []
        )
    )

    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            str(child_test),
            "-p",
            "tests.conftest",
            "-p",
            "is1_observer",
            "--headed",
            "-s",
            "-vv",
            "--tb=short",
            "-p",
            "no:cacheprovider",
        ],
        cwd=ROOT,
        env=environment,
        check=False,
    )

    assert completed.returncode == 0, (
        "IS-1R1S1: the child UI probes failed. "
        "Read their visible failure before assessing session cleanup."
    )

    evidence_path = tmp_path / "evidence.ttl"
    assert evidence_path.is_file(), (
        "IS-1R1S1: child-session completion evidence is missing."
    )

    graph = Graph().parse(evidence_path, format="turtle")
    assert _literal(graph, IS1.probeExitCode) == 0
    assert _literal(graph, IS1.completedProbes) == 2
    assert _literal(graph, IS1.interactiveSignIns) == 1, (
        "IS-1R1S1: exactly one real sign-in must serve both UI probes."
    )
    assert _literal(graph, IS1.closedContexts) == 2, (
        "IS-1R1S1: both isolated browser contexts must be closed."
    )
    assert _literal(graph, IS1.authenticationStateDiscarded) is True, (
        "IS-1R1S1: temporary authentication state remains cached after "
        "pytest fixture teardown. Discard both the session state and "
        "its identity key when regression testing completes."
    )