"""Exercise real HTTPS transport and the SQLite discovery path with isolated fixtures."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import shutil
import ssl
import subprocess
import threading
import pytest
from bms.config import ProxmoxSettings, Settings
from bms.runtime import build_scheduler
from bms.storage import Store


@pytest.mark.skipif(shutil.which('openssl') is None, reason='OpenSSL required for local TLS fixture')
def test_direct_tls_discovery(tmp_path):
    cert=tmp_path/'cert.pem';key=tmp_path/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
        '-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1',
        '-keyout',str(key),'-out',str(cert)],check=True,capture_output=True,timeout=10)
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            requests.append((self.path,self.headers.get('Authorization')))
            data=json.dumps({'data':[{'type':'lxc','node':'fixture','vmid':733,'name':'fixture','status':'running','disk':10,'maxdisk':100}]}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key)
    server.socket=context.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    token=tmp_path/'token';token.write_text('fixture-secret');token.chmod(0o600)
    try:
        origin=f'https://127.0.0.1:{server.server_port}'
        async def run(ca):
            settings=Settings(tmp_path/'bms.db',proxmox=ProxmoxSettings('pve',origin,'fixture@pve!bms',token,ca))
            store=Store(settings.database);scheduler=build_scheduler(settings,store)
            spec,probe=scheduler.checks['pve/discovery'];await scheduler._execute(spec,probe)
            return store
        store=asyncio.run(run(cert));assert store.current('pve/discovery')['state']=='OK'
        assert store.inventory('pve')[0]['metrics']['filesystem_used_bytes']==10
        assert requests==[('/api2/json/cluster/resources','PVEAPIToken=fixture@pve!bms=fixture-secret')]
        store=asyncio.run(run(None));assert store.current('pve/discovery')['state']=='UNKNOWN'
        assert not store.inventory('pve')[0]['source_available']
        assert len(requests)==1  # Untrusted TLS must fail before any HTTP credentials are sent.
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)


@pytest.mark.skipif(shutil.which('openssl') is None, reason='OpenSSL required for local TLS fixture')
def test_tls_server_name_verifies_certificate_name_not_connect_address(tmp_path):
    # The certificate names only 'fixture-node'; BMS connects to the loopback address.
    cert=tmp_path/'cert.pem';key=tmp_path/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
        '-subj','/CN=fixture-node','-addext','subjectAltName=DNS:fixture-node',
        '-keyout',str(key),'-out',str(cert)],check=True,capture_output=True,timeout=10)
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            requests.append(self.path)
            data=json.dumps({'data':[]}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key)
    names=[]
    context.sni_callback=lambda sock,name,ctx:names.append(name)
    server.socket=context.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    token=tmp_path/'token';token.write_text('fixture-secret');token.chmod(0o600)
    try:
        origin=f'https://127.0.0.1:{server.server_port}'
        async def run(name):
            settings=Settings(tmp_path/f'bms-{name}.db',proxmox=ProxmoxSettings('pve',origin,'fixture@pve!bms',token,cert,tls_server_name=name))
            store=Store(settings.database);scheduler=build_scheduler(settings,store)
            spec,probe=scheduler.checks['pve/discovery'];await scheduler._execute(spec,probe)
            return store.current('pve/discovery')['state']
        assert asyncio.run(run(None))=='UNKNOWN' and requests==[]
        assert asyncio.run(run('wrong-name'))=='UNKNOWN' and requests==[]
        assert asyncio.run(run('fixture-node'))=='OK' and requests==['/api2/json/cluster/resources']
        assert names[-1]=='fixture-node'
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)


def test_tls_server_name_validation(tmp_path):
    base=('pve','https://192.0.2.10:8006','fixture@pve!bms',tmp_path/'token')
    assert ProxmoxSettings(*base,tls_server_name='node-1.example.invalid').tls_server_name=='node-1.example.invalid'
    for bad in ('', 'a b', 'host:8006', 'a/b', 'x'*254, 'bad..name', 5):
        with pytest.raises(ValueError): ProxmoxSettings(*base,tls_server_name=bad)
