"""IT-76R1S3: Reject invalid startup-check configuration before contacting GraphDB."""

import logging
import re
from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from app import main
from app.adapters import customer_rdf_store


ENDPOINT = "graphdbEndpoint"
TIMEOUT = "graphdbStartupTimeoutSeconds"
ATTEMPTS = "graphdbStartupMaxAttempts"


class RepositoryList(BytesIO):
    status = 200

    def __init__(self):
        super().__init__(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')


@pytest.mark.parametrize(
    "setting, value",
    [
        pytest.param(ENDPOINT, None, id="missing-endpoint"),
        pytest.param(ENDPOINT, '""', id="empty-endpoint"),
        pytest.param(ENDPOINT, '"https://graph.example:99999"', id="invalid-port"),
        pytest.param(ENDPOINT, '"ftp://graph.example"', id="invalid-scheme"),
        pytest.param(ENDPOINT, '"https://a.example", "https://b.example"', id="two-endpoints"),
        pytest.param(TIMEOUT, None, id="missing-timeout"),
        pytest.param(TIMEOUT, "0", id="zero-timeout"),
        pytest.param(TIMEOUT, "-1", id="negative-timeout"),
        pytest.param(TIMEOUT, '"INF"^^xsd:double', id="infinite-timeout"),
        pytest.param(TIMEOUT, '"NaN"^^xsd:double', id="nan-timeout"),
        pytest.param(TIMEOUT, '"slow"', id="nonnumeric-timeout"),
        pytest.param(TIMEOUT, "1, 5", id="two-timeouts"),
        pytest.param(ATTEMPTS, None, id="missing-attempt-limit"),
        pytest.param(ATTEMPTS, "0", id="zero-attempts"),
        pytest.param(ATTEMPTS, "-1", id="negative-attempts"),
        pytest.param(ATTEMPTS, "1.5", id="fractional-attempts"),
        pytest.param(ATTEMPTS, '"unlimited"', id="unbounded-attempts"),
        pytest.param(ATTEMPTS, "1, 2", id="two-attempt-limits"),
    ],
)
def test_it_76_r1_s3_reject_invalid_startup_check_configuration(
    tmp_path, monkeypatch, caplog, setting, value
):
    settings = {ENDPOINT: '"https://graph.example"', TIMEOUT: "5", ATTEMPTS: "1"}
    settings[setting] = value
    path = tmp_path / "startup.ttl"
    path.write_text(
        "@prefix cfg: <https://dynamicontology.com/uad36/configuration#> .\n"
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
        "<urn:test:app> a cfg:ApplicationConfiguration .\n"
        + "".join(
            f"<urn:test:app> cfg:{name} {term} .\n"
            for name, term in settings.items() if term is not None
        ),
        encoding="utf-8",
    )
    calls = []
    ready = False

    def healthy_graphdb(request, *args, **kwargs):
        calls.append(request)
        return RepositoryList()

    @asynccontextmanager
    async def remaining_startup(application):
        # Isolate the real GraphDB gate from unrelated startup dependencies.
        yield

    monkeypatch.setattr(main.app.state, "startup_configuration_file", path)
    monkeypatch.setattr(customer_rdf_store, "urlopen", healthy_graphdb)
    monkeypatch.setattr(main, "_existing_lifespan", remaining_startup)
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    failure = None
    try:
        with TestClient(main.app):
            ready = True
    except RuntimeError as exc:
        failure = exc

    assert not ready, (
        f"IT-76R1S3: startup reached readiness with invalid cfg:{setting} "
        f"({value!r}) and made {len(calls)} GraphDB request(s)"
    )
    assert not calls, "Invalid configuration must prevent even a fallback probe"
    assert "GraphDB availability verified." not in caplog.messages
    assert failure is not None, "Startup must fail with a configuration diagnostic"
    diagnostic = str(failure).lower()
    field = {ENDPOINT: "endpoint", TIMEOUT: "timeout", ATTEMPTS: "attempt"}[setting]
    assert field in diagnostic, f"Diagnostic must identify {setting}: {diagnostic}"
    assert re.search(
        r"missing|required|invalid|expected|must|positive|finite|integer|"
        r"exactly one|configure\b|set\b|greater than|out of range",
        diagnostic,
    ), f"Explain the configuration error or how to correct it: {diagnostic}"
