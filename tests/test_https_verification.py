"""An HTTPS content check must report an untrusted certificate as a TLS failure."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import shutil
import ssl
import subprocess
import threading
import pytest
from bms.models import State
from bms.services import ServiceSettings, probe_service


@pytest.mark.skipif(shutil.which('openssl') is None, reason='OpenSSL required for local TLS fixture')
def test_https_check_reports_untrusted_certificate_as_tls_failure(tmp_path):
    cert=tmp_path/'cert.pem';key=tmp_path/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','40',
        '-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1',
        '-keyout',str(key),'-out',str(cert)],check=True,capture_output=True,timeout=10)
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            requests.append(self.path)
            body=b'fixture-ok'
            self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key)
    server.socket=context.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        url=f'https://127.0.0.1:{server.server_port}/health'
        def check(ca):
            return asyncio.run(probe_service(ServiceSettings('web','web','http','127.0.0.1',url=url,
                                                             expected_text='fixture-ok',ca_file=ca)))
        untrusted=check(None)
        assert (untrusted.state,untrusted.reason)==(State.CRITICAL,'tls_verification_failed')
        assert requests==[]  # Verification fails before any HTTP request is sent.
        trusted=check(cert)
        assert (trusted.state,trusted.reason)==(State.OK,'http_contract_met')
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)
