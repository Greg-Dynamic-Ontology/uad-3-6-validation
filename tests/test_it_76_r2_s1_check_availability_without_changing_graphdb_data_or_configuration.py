"""IT-76R2S1: Startup must work with repository-list permission alone."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.mark.parametrize("bindings", ['[]', '[{"id":{"type":"literal","value":"uad"}}]'],
                         ids=["empty-service", "existing-repository"])
def test_it_76_r2_s1_check_availability_without_changing_graphdb_data_or_configuration(
    tmp_path, monkeypatch, bindings
):
    requests = []
    response = (
        '{"head":{"vars":["id"]},"results":{"bindings":' + bindings + '}}'
    ).encode("utf-8")

    class ListOnlyGraphDB(BaseHTTPRequestHandler):
        """Permit only a bodyless repository list. Record even denied attempts."""

        def parse_request(self):
            if not super().parse_request():
                return False
            request = (
                self.command,
                self.path,
                self.headers.get_all("Content-Length", []),
                self.headers.get("Transfer-Encoding"),
                self.headers.get("X-HTTP-Method-Override"),
            )
            requests.append(request)
            if request not in (
                ("GET", "/repositories", [], None, None),
                ("GET", "/repositories", ["0"], None, None),
            ):
                self.send_error(403, "Only repository listing is permitted")
                return False
            return True

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/sparql-results+json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, format, *args):
            pass

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with ThreadingHTTPServer(("127.0.0.1", 0), ListOnlyGraphDB) as server:
        path = tmp_path / "startup.ttl"
        path.write_text(
            "@prefix cfg: <https://dynamicontology.com/uad36/configuration#> .\n"
            "<urn:it76:read-only> a cfg:ApplicationConfiguration ;\n"
            f"    cfg:graphdbEndpoint <http://127.0.0.1:{server.server_port}> ;\n"
            "    cfg:graphdbStartupTimeoutSeconds 5 ;\n"
            "    cfg:graphdbStartupMaxAttempts 1 .\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(app.state, "startup_configuration_file", path)
        worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            with TestClient(app):
                assert requests, "IT-76R2S1: startup skipped the repository-list check"
        finally:
            server.shutdown()
            worker.join()

    # Inspect the full history, including any errors swallowed by startup.
    for method, target, lengths, transfer, override in requests:
        assert method == "GET", f"IT-76R2S1: unexpected {method} request"
        assert target == "/repositories", f"IT-76R2S1: unexpected target {target}"
        assert lengths in ([], ["0"]), "Startup must not send a request payload"
        assert transfer is None, "Startup must not send a streamed payload"
        assert override is None, "Startup must not override the HTTP method"
