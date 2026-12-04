"""IT-76R1S1: Complete startup when GraphDB is available."""

import math
from email.message import Message
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from app.adapters import customer_rdf_store
from app.main import app


class RepositoryListResponse(BytesIO):
    """Simulate a successful GraphDB repository-list response."""

    status = 200

    def __init__(self):
        super().__init__(
            b'{"head":{"vars":["uri","id","title",'
            b'"readable","writable"]},'
            b'"results":{"bindings":[]}}'
        )
        self.headers = Message()
        self.headers["Content-Type"] = (
            "application/sparql-results+json"
        )

    def getcode(self):
        return self.status


def test_it_76_r1_s1_complete_startup_when_graphdb_is_available(
    monkeypatch: pytest.MonkeyPatch,
):
    """GraphDB availability must be verified before startup completes."""

    requests = []

    # Given the configured GraphDB service accepts a
    # read-only repository-list request.
    def simulated_urlopen(request, *, timeout):
        requests.append(
            {
                "method": request.get_method(),
                "url": request.full_url,
                "timeout": timeout,
                "body": request.data,
            }
        )

        # And returns HTTP 200 with a valid response.
        return RepositoryListResponse()

    monkeypatch.setattr(
        customer_rdf_store,
        "urlopen",
        simulated_urlopen,
    )

    # When UAD starts.
    with TestClient(app):

        # Then GraphDB availability has been checked
        # before application startup completes.
        assert requests, (
            "IT-76R1S1: UAD completed startup without "
            "verifying GraphDB availability."
        )

        request = requests[0]

        assert request["method"] == "GET"
        assert request["url"].endswith("/repositories")
        assert request["body"] is None

        assert math.isfinite(request["timeout"])
        assert request["timeout"] > 0
