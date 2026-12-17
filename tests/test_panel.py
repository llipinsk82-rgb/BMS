import re
from fastapi.testclient import TestClient
from bms.config import Settings,ProxmoxSettings
from bms.panel import PanelSettings, SECTIONS
from bms.runtime import build_scheduler
from bms.storage import Store
from bms.inventory import InventoryObject
from bms.models import utc_now
from bms.web import create_app


def fixture(tmp_path,proxmox=None):
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p),proxmox=proxmox)
    store=Store(settings.database)
    return build_scheduler(settings,store),store


def test_protected_all_eight_tabs_polish(tmp_path):
    scheduler,store=fixture(tmp_path)
    app=create_app(scheduler)
    with TestClient(app,base_url="https://fixture.invalid") as client:
        assert client.get("/").status_code==401
        assert client.get("/services",auth=("operator","bad")).status_code==401
        for key,label in SECTIONS:
            r=client.get("/"+key,auth=("operator","synthetic-long-password"))
            assert r.status_code==200 and label in r.text
            assert 'lang="pl"' in r.text
            assert r.headers["cache-control"]=="no-store"
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
            assert "synthetic-long-password" not in r.text
        assert "Brak danych" in client.get("/",auth=("operator","synthetic-long-password")).text
    with TestClient(app,base_url="http://fixture.invalid") as client:
        assert client.get("/",auth=("operator","synthetic-long-password")).status_code==401


def test_machine_policy_requires_csrf_and_escapes_names(tmp_path):
    source=ProxmoxSettings("fixture","https://fixture.invalid","fixture@pve!monitor",tmp_path/"missing")
    scheduler,store=fixture(tmp_path,source)
    key="fixture/qemu/731"
    store.apply_inventory("fixture",[InventoryObject(key,"qemu","<script>alert(1)</script>")],utc_now(),
                          observations={key:("running",{})})
    with TestClient(create_app(scheduler),base_url="https://fixture.invalid") as client:
        auth=("operator","synthetic-long-password")
        r=client.get("/machines",auth=auth)
        assert "&lt;script&gt;" in r.text and "<script>alert(1)</script>" not in r.text
        csrf=re.search(r'name="csrf" value="([^"]+)"',r.text).group(1)
        data={"csrf":"wrong","object_id":key,"expected_state":"running"}
        assert client.post("/machine-policy",data=data,auth=auth).status_code==403
        data["csrf"]=csrf
        assert client.post("/machine-policy",data=data,auth=auth,headers={"Origin":"https://else.invalid"}).status_code==403
        assert client.post("/machine-policy",data=data,auth=auth,follow_redirects=False).status_code==303
        assert store.inventory("fixture")[0]["expected_state"]=="running"
