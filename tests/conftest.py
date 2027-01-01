"""Shared pytest options, collection policy, clocks, and auth cleanup."""

from __future__ import annotations

from datetime import date
from inspect import unwrap
import sys

import pytest


CANONICAL_ARTIFACT_MARKER = "canonical_artifact"


# pytest-playwright holds a synchronous asyncio loop for as long as its
# Playwright fixture is alive. The default session scope prevents later tests
# from using asyncio.run() or managing their own sync_playwright() context.
# Override the five fixtures in the observed dependency chain together:
# keeping even one dependent fixture session-scoped would cause ScopeMismatch.
# Re-register the plugin's original fixture bodies rather than replacing its
# browser selection, launch/connect options, context options or teardown.
# Non-browser runs may still use conftest without the optional dev plugin.
try:
    from pytest_playwright import pytest_playwright as _playwright_plugin
except ModuleNotFoundError as exc:
    if exc.name != "pytest_playwright":
        raise
else:
    def _function_scoped_playwright_fixture(name: str):
        original = unwrap(getattr(_playwright_plugin, name))
        return pytest.fixture(scope="function", name=name)(original)

    playwright = _function_scoped_playwright_fixture("playwright")
    browser_type = _function_scoped_playwright_fixture("browser_type")
    launch_browser = _function_scoped_playwright_fixture("launch_browser")
    browser = _function_scoped_playwright_fixture("browser")
    browser_context_args = _function_scoped_playwright_fixture("browser_context_args")


@pytest.fixture(scope="session", autouse=True)
def discard_regression_authentication_after_session():
    """IS-1R1S1: discard temporary authentication after regression testing.

    Authentication remains available for reuse throughout this pytest
    session. Individual tests retain ownership of their isolated browser
    contexts.

    The finally block executes during fixture teardown, including normal
    test failures. It does not depend on successful test completion.

    Inspect sys.modules rather than importing the live authentication
    helper into sessions that never used it.

    This discards the local cached snapshot and identity key. It does not
    revoke the user's WorkOS session or change application authentication.
    """
    try:
        yield
    finally:
        auth = sys.modules.get("tests.it64_live_auth")
        if auth is not None:
            auth.discard_session()


@pytest.fixture
def required_data_baseline_clock(monkeypatch: pytest.MonkeyPatch) -> date:
    """Evaluate the historical SF1 baseline as of 2019-09-20.

    Tests must explicitly request this fixture. It preserves the historical
    XML and makes its age-dependent expectations repeatable.

    Production validation continues to use today's date. Chronology boundary
    tests retain their own separately recorded evaluation dates.
    """
    from app.services import date_chronology_required_data

    class BaselineDate(date):
        @classmethod
        def today(cls):
            return cls(2019, 9, 20)

    monkeypatch.setattr(
        date_chronology_required_data,
        "date",
        BaselineDate,
    )
    return BaselineDate.today()


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the explicit comprehensive-artifact test switch."""
    parser.addoption(
        "--run-canonical-artifact",
        action="store_true",
        default=False,
        help="run comprehensive canonical Logical Schema artifact tests",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Document the marker so pytest never reports an unknown marker."""
    config.addinivalue_line(
        "markers",
        "canonical_artifact: comprehensive canonical artifact verification",
    )


def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    """Deselect comprehensive artifact tests unless explicitly requested."""
    # IS-1: the test that explicitly verifies fresh sign-in runs first.
    # Provider session revocation runs last, after all ordinary consumers.
    # Stable sorting preserves all other relative ordering and every node ID.
    def authentication_order(item):
        path = item.nodeid.split("::", 1)[0]
        if path.endswith("test_it_66_r1_s1_reach_account_validation_after_sign_in.py"):
            return 0
        if path.endswith("test_it_75_r2_s1_sign_out_from_customer_account_page.py"):
            return 2
        return 1

    items.sort(key=authentication_order)

    if config.getoption("--run-canonical-artifact"):
        return

    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []

    for item in items:
        if CANONICAL_ARTIFACT_MARKER in item.keywords:
            deselected.append(item)
        else:
            selected.append(item)

    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected