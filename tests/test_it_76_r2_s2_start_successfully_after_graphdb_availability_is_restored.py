"""IT-76R2S2: Every startup must use a fresh GraphDB result."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from fastapi.testclient import TestClient

from app.main import app


def test_it_76_r2_s2_start_successfully_after_graphdb_availability_is_restored(
    tmp_path, monkeypatch
):
    """Keep the same application, endpoint and configuration across all starts."""
    probes = []
    status = 200

    class GraphDB(BaseHTTPRequestHandler):
        def do_GET(self):
            current = status
            probes.append((self.path, current))
            if self.path != "/repositories":
                self.send_error(404)
                return
            if current == 503:
                self.send_error(503)
                return
            body = b'{"head":{"vars":["id"]},"results":{"bindings":[]}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/sparql-results+json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with ThreadingHTTPServer(("127.0.0.1", 0), GraphDB) as server:
        endpoint = f"http://127.0.0.1:{server.server_port}"
        configuration = tmp_path / "startup.ttl"
        configuration.write_text(
            "@prefix cfg: <https://dynamicontology.com/uad36/configuration#> .\n"
            "<urn:it76:recovery> a cfg:ApplicationConfiguration ;\n"
            f"    cfg:graphdbEndpoint <{endpoint}> ;\n"
            "    cfg:graphdbStartupTimeoutSeconds 5 ;\n"
            "    cfg:graphdbStartupMaxAttempts 1 .\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(app.state, "startup_configuration_file", configuration)
        worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            # A previous successful startup must not authorize a later one.
            with TestClient(app):
                assert probes == [("/repositories", 200)], (
                    "IT-76R2S2: missing initial successful GraphDB check"
                )

            status = 503
            with pytest.raises(RuntimeError, match="service unavailable") as failure:
                with TestClient(app):
                    pytest.fail("IT-76R2S2: UAD became ready during the outage")
            assert endpoint in str(failure.value)
            assert probes == [("/repositories", 200), ("/repositories", 503)], (
                "IT-76R2S2: the failed startup must check the configured service"
            )

            # Restore only the service. Do not clear state or re-import the app.
            status = 200
            with TestClient(app):
                assert probes == [
                    ("/repositories", 200),
                    ("/repositories", 503),
                    ("/repositories", 200),
                ], "IT-76R2S2: startup resumed without a fresh successful check"
        finally:
            server.shutdown()
            worker.join()
