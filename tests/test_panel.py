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
    with TestClient(create_app(scheduler),base_url="https://fixture.invalid",headers={"origin":"https://fixture.invalid"}) as client:
        auth=("operator","synthetic-long-password")
        assert "&lt;script&gt;" in client.get("/machines",auth=auth).text
        r=client.get("/machines?m="+key,auth=auth)  # the policy form lives in the detail panel
        assert "&lt;script&gt;" in r.text and "<script>alert(1)</script>" not in r.text
        csrf=re.search(r'name="csrf" value="([^"]+)"',r.text).group(1)
        data={"csrf":"wrong","object_id":key,"expected_state":"running"}
        assert client.post("/machine-policy",data=data,auth=auth).status_code==403
        data["csrf"]=csrf
        assert client.post("/machine-policy",data=data,auth=auth,headers={"Origin":"https://else.invalid"}).status_code==403
        r=client.post("/machine-policy",data=data,auth=auth,follow_redirects=False)
        assert r.status_code==303 and r.headers["location"]=="/machines?m=fixture/qemu/731#szczegoly"
        assert store.inventory("fixture")[0]["expected_state"]=="running"


def services_fixture(tmp_path):
    from bms.services import ServiceSettings
    from bms.models import Observation, State
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    services=(ServiceSettings("svc-a-ok","obj-a","tcp","fixture.invalid",port=1),
              ServiceSettings("svc-b-never","obj-b","tcp","fixture.invalid",port=2),
              ServiceSettings("svc-c-down","obj-c","tcp","fixture.invalid",port=3))
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p),services=services)
    store=Store(settings.database)
    scheduler=build_scheduler(settings,store)
    for s in services:
        store.register(s.spec())
    now=utc_now()
    store.record("svc-a-ok",Observation(State.OK,"tcp_connected",observed_at=now))
    store.record("svc-c-down",Observation(State.CRITICAL,"service_unreachable",observed_at=now))
    return scheduler


def test_problems_are_listed_before_healthy_rows(tmp_path):
    scheduler=services_fixture(tmp_path)
    client=TestClient(create_app(scheduler),base_url="https://fixture.invalid")  # no lifespan: no live probes
    text=client.get("/services",auth=("operator","synthetic-long-password")).text
    assert text.index("svc-c-down")<text.index("svc-b-never")<text.index("svc-a-ok")


def test_dashboard_names_problem_objects_with_freshness(tmp_path):
    scheduler=services_fixture(tmp_path)
    client=TestClient(create_app(scheduler),base_url="https://fixture.invalid")  # no lifespan: no live probes
    text=client.get("/",auth=("operator","synthetic-long-password")).text
    problems=text[text.index("Wymagają uwagi"):text.index('aria-label="Podsumowanie źródeł"')]
    assert "svc-c-down" in problems and "svc-b-never" in problems and "svc-a-ok" not in problems
    assert problems.index("svc-c-down")<problems.index("svc-b-never")
    assert "Jeszcze nie sprawdzono" in problems and "brak odczytu" in problems
    assert "najstarszy odczyt" in text
    # hero (ring + headline), then the problems, then the KPI card: problems first
    assert text.index('class="card hero span"')<text.index("Wymagają uwagi")<text.index('aria-label="Podsumowanie źródeł"')
    assert ">1 problem</h1>" in text

def test_every_list_row_expands_to_labelled_details(tmp_path):
    scheduler=services_fixture(tmp_path)
    client=TestClient(create_app(scheduler),base_url="https://fixture.invalid")  # no lifespan: no live probes
    text=client.get("/services",auth=("operator","synthetic-long-password")).text
    assert len(re.findall(r'<details class="row [A-Z_]+" id="services-',text))==3 and "<table" not in text
    assert text.count("<dt>Odczyt</dt>")==3
    assert "Połączenie TCP nawiązane." in text and "Kod kontroli: tcp_connected" not in text
