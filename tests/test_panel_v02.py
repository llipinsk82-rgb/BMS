"""Panel v0.2: mobile-first rows, dashboard tiles and grouping, machine policies from configuration."""
import re
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from bms.config import Settings, ProxmoxSettings, load_settings
from bms.inventory import InventoryObject
from bms.models import Observation, State, utc_now
from bms.panel import PanelSettings, SECTIONS
from bms.runtime import build_scheduler
from bms.services import ServiceSettings
from bms.storage import Store
from bms.web import create_app

AUTH=("operator","synthetic-long-password")
METRICS={"cpu_percent":12.5,"memory_used_bytes":512,"memory_capacity_bytes":1024,
         "filesystem_used_bytes":250,"filesystem_capacity_bytes":1000,"uptime_seconds":7200}


def build(tmp_path,running=(),offline=(),public_origin=None,services=()):
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    source=ProxmoxSettings("fixture","https://fixture.invalid","fixture@pve!monitor",tmp_path/"missing",
                           expected_running=tuple(running),expected_offline=tuple(offline))
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p,public_origin),proxmox=source,services=services)
    store=Store(settings.database)
    objects=[InventoryObject("fixture/qemu/701","qemu","alpha"),InventoryObject("fixture/lxc/702","lxc","beta"),
             InventoryObject("fixture/lxc/703","lxc","gamma"),InventoryObject("fixture/qemu/704","qemu","delta"),
             InventoryObject("fixture/qemu/705","qemu","epsilon")]
    store.apply_inventory("fixture",objects,utc_now()-120,observations={
        "fixture/qemu/701":("running",METRICS),"fixture/lxc/702":("running",METRICS),
        "fixture/lxc/703":("stopped",{"cpu_percent":None}),"fixture/qemu/704":("running",{}),
        "fixture/qemu/705":("running",{})})
    return build_scheduler(settings,store),store


def test_config_policy_overrides_panel_and_locks_the_form(tmp_path):
    scheduler,store=build(tmp_path,running=(701,702),offline=(703,))
    client=TestClient(create_app(scheduler),base_url="https://fixture.invalid",headers={"origin":"https://fixture.invalid"})
    ids={"alpha":"fixture/qemu/701","beta":"fixture/lxc/702","gamma":"fixture/lxc/703","delta":"fixture/qemu/704"}
    def row(name):
        page=client.get("/machines?m="+ids[name],auth=AUTH).text
        return re.search(r'<section class="card mdet [A-Z_]+" id="szczegoly".*?</section>',page,re.S).group(0)
    assert 'b OK' in row("alpha") and "Stan zgodny" in row("alpha") and "(konfiguracja)" in row("alpha")
    assert 'b EXPECTED_OFFLINE' in row("gamma") and "<form" not in row("gamma")
    assert "Polityka ustawiona w konfiguracji" in row("beta")
    # unlisted guests keep the panel policy: pending is UNKNOWN, never OK
    assert 'b UNKNOWN' in row("delta") and "<form" in row("delta") and "(panel)" in row("delta")
    csrf=re.search(r'name="csrf" value="([^"]+)"',row("delta")).group(1)
    r=client.post("/machine-policy",data={"csrf":csrf,"object_id":"fixture/qemu/701","expected_state":"stopped"},auth=AUTH)
    assert r.status_code==409 and store.inventory("fixture")[0]["expected_state"]=="pending"
    r=client.post("/machine-policy",data={"csrf":csrf,"object_id":"fixture/qemu/704","expected_state":"running"},auth=AUTH,follow_redirects=False)
    assert r.status_code==303


def test_dashboard_groups_same_reason_into_one_row_and_counts_tiles(tmp_path):
    scheduler,_=build(tmp_path,running=(701,702),offline=(703,))
    text=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/",auth=AUTH).text
    attention=text[text.index("Wymagają uwagi"):text.index('aria-label="Podsumowanie źródeł"')]
    # 704 and 705 have no policy: one grouped row, not two
    assert attention.count('class="row group UNKNOWN"')==1 and "Maszyny: 2 obiekty" in attention
    assert "Czeka na politykę stanu" in attention and "delta" in attention and "epsilon" in attention
    kpis=text[text.index('aria-label="Podsumowanie źródeł"'):]
    assert kpis.count('class="kpi"')==4
    machines=kpis[kpis.index("Maszyny"):kpis.index("Kopie zapasowe")]
    # 3 of 5 OK (2 running + 1 intended offline); the two without policy are not counted as OK
    assert '3<small>z 5 sprawnych</small>' in machines and 'big UNKNOWN' in machines
    assert "źródło nieskonfigurowane" in kpis and "luki monitoringu" in text
    assert '<h1 class="UNKNOWN">2 bez danych</h1>' in text and 'aria-label="3 z 5 obiektów sprawnych' in text


def test_overall_is_worst_monitored_state_and_gaps_are_counted_apart(tmp_path):
    scheduler,_=build(tmp_path,running=(701,702,704,705),offline=(703,))
    text=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/",auth=AUTH).text
    # every monitored object is fine; four unconfigured sources are gaps, not an UNKNOWN overall state
    assert '<h1 class="OK">Wszystko działa</h1>' in text and "4 luki monitoringu" in text
    assert 'href="/settings#luki"' in text and "Wymagają uwagi" not in text
    settings=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/settings",auth=AUTH).text
    gaps=settings[settings.index('id="luki"'):]
    assert gaps.count('<details class="row gap">')==4 and "Co zamknie lukę" in gaps
    assert "Token Hubu tylko do odczytu" in gaps


def test_no_monitored_source_at_all_is_unknown(tmp_path):
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p))
    text=TestClient(create_app(build_scheduler(settings,Store(settings.database))),base_url="https://fixture.invalid").get("/",auth=AUTH).text
    assert '<h1 class="UNKNOWN">Brak danych</h1>' in text and "5 luk monitoringu" in text
    assert 'aria-label="Brak monitorowanych obiektów: brak danych"' in text


def test_real_unknown_still_counts_in_overall(tmp_path):
    from bms.services import ServiceSettings
    scheduler,store=build(tmp_path,running=(701,702,704,705),offline=(703,),
                          services=(ServiceSettings("svc-never","obj","tcp","fixture.invalid",port=1),))
    store.register(scheduler.settings.services[0].spec())
    text=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/",auth=AUTH).text
    assert '<h1 class="UNKNOWN">1 bez danych</h1>' in text and "3 luki monitoringu" in text
    assert "svc-never" in text[text.index("Wymagają uwagi"):]


def test_known_gaps_from_configuration_are_listed(tmp_path):
    from bms.config import KnownGap
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p),
                      known_gaps=(KnownGap("Fixture health","Firewall drops BMS.","Allow the BMS address."),))
    text=TestClient(create_app(build_scheduler(settings,Store(settings.database))),base_url="https://fixture.invalid").get("/",auth=AUTH).text
    assert "6 luk monitoringu" in text
    text=TestClient(create_app(build_scheduler(settings,Store(settings.database))),base_url="https://fixture.invalid").get("/settings",auth=AUTH).text
    assert "Fixture health" in text and "Allow the BMS address." in text


def test_lists_put_problems_first_ok_next_and_intended_offline_last(tmp_path):
    scheduler,_=build(tmp_path,running=(701,702),offline=(703,))
    text=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/machines",auth=AUTH).text
    order=[text.index(f'>{name}</a>') for name in ("delta","alpha","gamma")]  # UNKNOWN, OK, EXPECTED_OFFLINE
    assert order==sorted(order)


def test_machine_rows_show_bars_and_never_draw_missing_metrics_as_zero(tmp_path):
    scheduler,_=build(tmp_path,running=(701,702),offline=(703,))
    text=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/machines",auth=AUTH).text
    assert 'title="RAM 50.0%"' in text and 'style="--w:0.50"' in text
    assert 'title="CPU: brak danych"' in text and 'width:0%' not in text
    detail=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/machines?m=fixture/qemu/701",auth=AUTH).text
    assert "2 min temu" in detail and "<time" in detail
    assert "2 godz. 0 min" in detail  # uptime in details


def test_states_carry_a_symbol_and_text_not_only_colour(tmp_path):
    scheduler,_=build(tmp_path,running=(701,),offline=(703,))
    text=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/machines",auth=AUTH).text
    assert re.search(r'class="b UNKNOWN" role="img" aria-label="Brak danych"[^>]*>\?<',text)
    assert re.search(r'class="b OK" role="img" aria-label="Sprawny"[^>]*>✓<',text)
    assert re.search(r'class="b EXPECTED_OFFLINE" role="img" aria-label="Planowo wyłączony"[^>]*>–<',text)


def test_navigation_has_phone_menu_and_problem_counts(tmp_path):
    scheduler,_=build(tmp_path)
    text=TestClient(create_app(scheduler),base_url="https://fixture.invalid").get("/services",auth=AUTH).text
    assert '<details class="menu"><summary aria-label="Menu: Usługi">' in text and '<nav class="deskn"' in text
    for key,label in SECTIONS:
        assert text.count(f'<a href="/{key}"')==2
    # five guests without policy -> the Machines link carries a count of 5
    assert re.search(r'<a href="/machines"><span>Maszyny</span><span class="n UNKNOWN" aria-label="5 wymaga uwagi">5</span>',text)


def test_public_origin_accepted_for_policy_form_behind_proxy(tmp_path):
    scheduler,store=build(tmp_path,public_origin="https://panel.fixture.invalid")
    client=TestClient(create_app(scheduler),base_url="https://10.0.0.1:8765")
    csrf=re.search(r'name="csrf" value="([^"]+)"',client.get("/machines?m=fixture/qemu/704",auth=AUTH).text).group(1)
    data={"csrf":csrf,"object_id":"fixture/qemu/704","expected_state":"running"}
    assert client.post("/machine-policy",data=data,auth=AUTH,headers={"Origin":"https://other.invalid"}).status_code==403
    r=client.post("/machine-policy",data=data,auth=AUTH,headers={"Origin":"https://panel.fixture.invalid"},follow_redirects=False)
    assert r.status_code==303


@pytest.mark.parametrize("origin",["http://panel.invalid","https://panel.invalid/","https://panel.invalid/x","https://u@panel.invalid",""])
def test_public_origin_rejects_anything_but_a_bare_https_origin(tmp_path,origin):
    with pytest.raises(ValueError):
        PanelSettings("operator",tmp_path/"p",origin)


def write_config(tmp_path,proxmox_extra="",panel_extra=""):
    cfg=tmp_path/"config.toml"
    cfg.write_text(f'''database = "db.sqlite"
[proxmox]
source_id = "fixture"
origin = "https://fixture.invalid"
token_id = "fixture@pve!monitor"
token_file = "token"
{proxmox_extra}
[panel]
username = "operator"
password_file = "password"
{panel_extra}
''')
    return cfg


def test_config_loads_machine_policies_and_public_origin(tmp_path):
    settings=load_settings(write_config(tmp_path,"expected_running = [900, 901]\nexpected_offline = [902]",
                                        'public_origin = "https://panel.fixture.invalid"'))
    assert settings.proxmox.expected_running==(900,901) and settings.proxmox.expected_offline==(902,)
    assert settings.proxmox.configured_policy("lxc","fixture/lxc/902")=="stopped"
    assert settings.proxmox.configured_policy("node","fixture/node/900") is None
    assert settings.panel.public_origin=="https://panel.fixture.invalid"


@pytest.mark.parametrize("extra",["expected_running = [900]\nexpected_offline = [900]","expected_running = [900, 900]",
                                  'expected_running = ["900"]',"expected_running = [0]","expected_running = 900",
                                  "expected_offline = [true]"])
def test_config_rejects_invalid_machine_policies(tmp_path,extra):
    with pytest.raises(ValueError):
        load_settings(write_config(tmp_path,extra))


def test_backups_tab_names_running_guests_without_any_plan(tmp_path):
    from bms.models import CheckSpec
    _,store=build(tmp_path)
    store.register(CheckSpec("fixture/backups","fixture",300,30,900))
    store.apply_backup_snapshot("fixture/backups",[{"plan_id":"daily","vmid":701,"state":"OK","reason":"backup_present"}],utc_now())
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",tmp_path/"password"),
                      proxmox=ProxmoxSettings("fixture","https://fixture.invalid","fixture@pve!monitor",tmp_path/"missing",
                                              backup_enabled=True,expected_running=(701,702),expected_offline=(703,)))
    text=TestClient(create_app(build_scheduler(settings,store)),base_url="https://fixture.invalid").get("/backups",auth=AUTH).text
    assert "daily / 701" in text and "alpha (701)" in text and "Kopia w terminie" in text
    assert "bez żadnego planu kopii w Proxmox: beta (702)." in text
