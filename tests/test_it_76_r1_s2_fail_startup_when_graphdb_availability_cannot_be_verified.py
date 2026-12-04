"""IT-76R1S2: Fail startup when GraphDB cannot be verified."""

import logging
import math
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError

import pytest
from fastapi.testclient import TestClient
from rdflib import Graph, Namespace, RDF

from app.adapters import customer_rdf_store
from app.main import app


class InvalidRepositoryListResponse(BytesIO):
    """HTTP 200 with an invalid repository-list response."""

    status = 200

    def __init__(self):
        super().__init__(b'{"unexpected": "response"}')
        self.headers = Message()
        self.headers["Content-Type"] = (
            "application/sparql-results+json"
        )

    def getcode(self):
        return self.status


@pytest.mark.parametrize(
    "condition, category",
    [
        ("connection_refused", "connection failed"),
        ("timeout", "timeout"),
        ("http_401", "authentication failed"),
        ("http_403", "access denied"),
        ("http_503", "service unavailable"),
        ("invalid_response", "unexpected response"),
    ],
    ids=[
        "connection-refused",
        "timeout",
        "authentication-failed",
        "access-denied",
        "service-unavailable",
        "unexpected-response",
    ],
)
def test_it_76_r1_s2_fail_startup_when_graphdb_availability_cannot_be_verified(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    condition: str,
    category: str,
):
    """Unverified GraphDB availability must prevent UAD startup."""

    cfg = Namespace(
        "https://dynamicontology.com/uad36/configuration#"
    )

    configuration = Graph().parse(
        app.state.configuration_file,
        format="turtle",
    )

    configuration_subjects = list(
        configuration.subjects(
            RDF.type,
            cfg.ApplicationConfiguration,
        )
    )

    assert len(configuration_subjects) == 1

    endpoints = list(
        configuration.objects(
            configuration_subjects[0],
            cfg.graphdbEndpoint,
        )
    )

    assert len(endpoints) == 1

    endpoint = str(endpoints[0]).rstrip("/")
    requests = []
    credential_sentinel = "IT76_TEST_SECRET_DO_NOT_EXPOSE"

    # Given the configured GraphDB check encounters
    # the specified failure condition.
    def simulated_urlopen(request, *, timeout):
        requests.append(
            {
                "method": request.get_method(),
                "url": request.full_url,
                "timeout": timeout,
                "body": request.data,
            }
        )

        if condition == "connection_refused":
            raise URLError(
                ConnectionRefusedError(
                    f"Connection refused: {credential_sentinel}"
                )
            )

        if condition == "timeout":
            raise TimeoutError(
                f"Request timed out: {credential_sentinel}"
            )

        if condition in {"http_401", "http_403", "http_503"}:
            status = int(condition.split("_")[1])

            raise HTTPError(
                request.full_url,
                status,
                credential_sentinel,
                Message(),
                BytesIO(credential_sentinel.encode("utf-8")),
            )

        return InvalidRepositoryListResponse()

    monkeypatch.setattr(
        customer_rdf_store,
        "urlopen",
        simulated_urlopen,
    )

    startup_completed = False

    # When UAD starts.
    with caplog.at_level(logging.INFO):
        with pytest.raises(Exception) as startup_error:
            with TestClient(app):
                startup_completed = True

    # Then UAD fails startup.
    assert not startup_completed, (
        "IT-76R1S2: UAD completed startup despite "
        "unverified GraphDB availability."
    )

    # And the configured service was actually checked.
    assert requests, (
        "IT-76R1S2: No GraphDB startup request was made."
    )

    # And the check respects the current attempt bound.
    assert len(requests) == 1, (
        "IT-76R1S2: GraphDB startup check exceeded "
        "the current attempt limit."
    )

    for request in requests:
        assert request["method"] == "GET"
        assert request["url"] == endpoint + "/repositories"
        assert request["body"] is None

        # Current IT-76R1S1 timeout bound.
        assert math.isfinite(request["timeout"])
        assert 0 < request["timeout"] <= 5

    # And UAD does not record successful verification.
    assert "graphdb availability verified" not in (
        caplog.text.casefold()
    )

    # And the operator receives the required diagnostic.
    diagnostic = (
        str(startup_error.value) + "\n" + caplog.text
    )

    assert category.casefold() in diagnostic.casefold(), (
        f"IT-76R1S2: Expected diagnostic category "
        f"'{category}'."
    )

    # And the diagnostic identifies the configured endpoint.
    assert endpoint in diagnostic, (
        "IT-76R1S2: Startup diagnostic does not identify "
        "the configured GraphDB endpoint."
    )

    # And credentials are not exposed.
    assert credential_sentinel not in diagnostic, (
        "IT-76R1S2: Startup diagnostic exposes "
        "sensitive information."
    )
