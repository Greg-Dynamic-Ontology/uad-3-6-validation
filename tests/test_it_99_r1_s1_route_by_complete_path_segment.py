"""IT-99R1S1. Offline HTTPS entry point with distinct simulated Railway services."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPSConnection
from importlib import import_module
from importlib.util import find_spec
import socket
import ssl
from threading import Thread
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.responses import PlainTextResponse

HOST = "dynamicontology.com"


@pytest.fixture(scope="module")
def tls(tmp_path_factory):
    directory = tmp_path_factory.mktemp("it99")
    cert_file, key_file = directory / "cert.pem", directory / "key.pem"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_file, key_file, ssl.create_default_context(cafile=str(cert_file))


@contextmanager
def gateway(tls):
    module = "app.railway_routing"
    assert find_spec(module) is not None, "IT-99 requires a Railway HTTPS routing entry point"
    factory = import_module(module).create_router
    app = factory(production=PlainTextResponse("production"), qa=PlainTextResponse("QA"),
                  website=PlainTextResponse("website"))
    with local_https(app, tls) as endpoint:
        yield endpoint


@contextmanager
def local_https(app, tls):
    cert, key, context = tls
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, ssl_certfile=str(cert), ssl_keyfile=str(key),
                                access_log=False, lifespan="off", ws="none", log_level="error")
        server = uvicorn.Server(config)
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.01)
            assert server.started, "Local TLS fixture did not start"
            yield listener.getsockname(), context
        finally:
            server.should_exit = True
            thread.join(timeout=5)


@pytest.mark.parametrize("path,base,environment", [
    ("/uad", "/uad", "production"),
    ("/uad/", "/uad", "production"),
    ("/uad-qa", "/uad-qa", "QA"),
    ("/uad-qa/", "/uad-qa", "QA"),
])
def test_route_by_complete_path_segment(tls, path, base, environment):
    with gateway(tls) as (address, context):
        check_route(address, context, path, base, environment)


def check_route(address, context, path, base, environment):
    url = f"https://{HOST}{path}"
    visited = set()
    for _ in range(6):
        assert url not in visited, "Redirect loop"
        visited.add(url)
        target = urlsplit(url)
        assert target.scheme == "https" and target.netloc == HOST
        assert target.path in (base, base + "/")
        # Connect only to loopback. Keep the public hostname for TLS, SNI and Host.
        client = HTTPSConnection(HOST, context=context, timeout=5)
        try:
            client.sock = context.wrap_socket(socket.create_connection(address, timeout=5),
                                              server_hostname=HOST)
            client.request("GET", target.path + ("?" + target.query if target.query else ""))
            response = client.getresponse()
            body = response.read()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                assert location
                url = urljoin(url, location)
                continue
            assert response.status == 200
            assert body.decode() == environment
            return
        finally:
            client.close()
    pytest.fail("Too many canonical redirects")
