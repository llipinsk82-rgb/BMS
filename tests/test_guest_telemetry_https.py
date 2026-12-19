import asyncio
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import shutil
import ssl
import subprocess
from threading import Thread

import pytest

from bms.adapters.guest_telemetry import GuestTelemetryPoll, GuestTelemetrySettings
from bms.guest_memory import guest_reading
from bms.models import State, utc_now
from bms.storage import Store


HOST = "00000000-0000-0000-0000-000000000001"
TOKEN = "bms_" + "A" * 43
OTHER = "bms_" + "B" * 43
PATH = f"/api/bms/v1/hosts/{HOST}/telemetry"


pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="OpenSSL required for local TLS fixture")


@pytest.fixture
def ingress(tmp_path):
    cert = tmp_path / "certificate.pem"
    key = tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
                    "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    observed = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            authorized = self.headers.get("Authorization") == "Bearer " + TOKEN
            observed.append((self.path, authorized))
            if self.path != PATH:
                self.send_error(404)
                return
            if not authorized:
                self.send_error(401)
                return
            body = json.dumps({
                "memory_total_bytes": 100,
                "memory_available_bytes": 30,
                "os_name": "Linux",
                "telemetry_updated_at": datetime.now(timezone.utc).isoformat(),
            }).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(cert, key)
        server.socket = server_context.wrap_socket(server.socket, server_side=True)
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield server.server_port, cert, observed
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize(("hostname", "trusted", "credential", "state", "requests"), [
    ("localhost", True, TOKEN, State.OK, [(PATH, True)]),
    ("localhost", True, OTHER, State.UNKNOWN, [(PATH, False)]),
    ("localhost", False, TOKEN, State.UNKNOWN, []),
    ("127.0.0.1", True, TOKEN, State.UNKNOWN, []),
])
def test_ingress(tmp_path, ingress, hostname, trusted, credential, state, requests):
    port, cert, observed = ingress
    config = GuestTelemetrySettings("ram", f"https://{hostname}:{port}", tmp_path / "unused",
                                    ca_file=cert if trusted else None,
                                    guest_hosts={"fixture/qemu/801": HOST})
    store = Store(tmp_path / "db")
    result = asyncio.run(GuestTelemetryPoll(store, config, credential)())
    assert result.state == state
    assert observed == requests
    if state is State.OK:
        row, = store.agents(config.source_id)
        reading, reason = guest_reading(row, utc_now(), 180)
        assert reason == "guest_memory_fresh"
        assert reading.pressure == 70
        assert reading.swap is None
