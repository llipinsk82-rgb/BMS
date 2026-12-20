"""Guest memory from Sentinel telemetry: pressure = 100*(1 - MemAvailable/MemTotal), swap shown separately,
Proxmox RAM kept as its own metric, Proxmox fallback labelled and never confirmed guest pressure."""
from dataclasses import replace
from datetime import datetime, timezone
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from bms.adapters.guest_telemetry import GuestTelemetryPoll, GuestTelemetrySettings, guest_memory_samples
from bms.adapters.sentinel import SentinelSettings
from bms.config import ProxmoxSettings, Settings, load_settings
from bms.guest_memory import guest_reading, memory_view, telemetry_memory
from bms.inventory import InventoryObject
from bms.models import State, utc_now
from bms.panel import PanelSettings, judged_machine_sample, nearest_guest
from bms.runtime import build_scheduler
from bms.storage import Store
from bms.web import create_app

AUTH=("operator","synthetic-long-password")
GiB=1024**3
VM,CT="fixture/qemu/801","fixture/lxc/901"
UUID_VM,UUID_CT="00000000-0000-0000-0000-0000000000a1","00000000-0000-0000-0000-0000000000a2"


def iso(ts):
    return datetime.fromtimestamp(ts,timezone.utc).isoformat()


def host(host_id=UUID_VM,*,total=8*GiB,available=6*GiB,swap=None,os_name="Debian GNU/Linux",age=5,now=None):
    """Hub host row in the shape the Hub returns (fields observed 2026-12-19; synthetic values)."""
    now=now or utc_now()
    telemetry={"architecture":"x86_64","cpu_count":2,"kernel_release":"6.1.0-fixture","os_name":os_name,"os_version":"12",
               "memory_total_bytes":total,"memory_available_bytes":available,
               "storage_free_bytes":10*GiB,"storage_total_bytes":20*GiB,"uptime_seconds":1000,
               "service_health":{"services":[{"name":"fixture","state":"active"}],"truncated":False}}
    if swap is not None:
        telemetry.update(swap_total_bytes=swap[0],swap_free_bytes=swap[1])
    return dict(host_id=host_id,hostname="fixture-guest",label=None,agent_version="0.1.0",status="online",
                last_seen_at=iso(now-age),capabilities=["heartbeat"],telemetry=telemetry,telemetry_updated_at=iso(now-age))


def agent_rows(hosts):
    """Stored per-guest rows as GuestTelemetryPoll writes them (host_id + normalized memory block)."""
    rows=[dict(host_id=h["host_id"],memory=telemetry_memory(h)) for h in hosts]
    return [r for r in rows if r["memory"] is not None]


def metrics(ram=0.5,total=8*GiB):
    return {"cpu_percent":5.0,"memory_used_bytes":ram*total,"memory_capacity_bytes":total,
            "filesystem_used_bytes":GiB,"filesystem_capacity_bytes":4*GiB,"uptime_seconds":3600}


def build(tmp_path,*,vm_ram=0.92,ct_ram=0.5,hosts=(),mapping=None,source_ok=True,agents_at=None):
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    proxmox=ProxmoxSettings("fixture","https://fixture.invalid","fixture@pve!monitor",tmp_path/"missing",expected_running=(801,901))
    sentinel=GuestTelemetrySettings("fixture-guest-telemetry","https://fixture.invalid",tmp_path/"missing",
                              guest_hosts=mapping if mapping is not None else {VM:UUID_VM,CT:UUID_CT})
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p),proxmox=proxmox,guest_telemetry=sentinel)
    store=Store(settings.database)
    now=utc_now()
    store.apply_inventory("fixture",[InventoryObject(VM,"qemu","vm-a"),InventoryObject(CT,"lxc","ct-a")],now-30,
                          observations={VM:("running",metrics(vm_ram)),CT:("running",metrics(ct_ram,GiB))})
    by_host = {host_id: object_id for object_id, host_id in sentinel.guest_hosts}
    rows = [dict(row, object_id=by_host.get(row["host_id"])) for row in agent_rows(hosts)]
    store.apply_agent_snapshot(sentinel.source_id, rows, agents_at or now-20)
    if not source_ok:
        store.mark_source_unavailable(sentinel.source_id,now-10)
    return build_scheduler(settings,store),store,sentinel


def get(scheduler,path):
    return TestClient(create_app(scheduler),base_url="https://fixture.invalid").get(path,auth=AUTH)


def detail(scheduler,key):
    text=get(scheduler,"/machines?m="+key).text
    card=re.search(r'<section class="card mdet ([A-Z_]+)" id="szczegoly"(.*?)</section>',text,re.S)
    return card.group(1),card.group(2)


# ---------------------------------------------------------------- parsing the real Hub shape

def test_telemetry_memory_parses_hub_row_and_fits_snapshot_limit():
    now=utc_now()
    row=host(total=8325906432,available=6141329408,now=now)
    agent=agent_rows([row])[0]
    m=agent["memory"]
    assert m["total"]==8325906432 and m["available"]==6141329408 and m["os_name"]=="Debian GNU/Linux"
    assert m["swap_total"] is None and m["swap_free"] is None  # agent 0.1.0 does not report swap
    assert abs(m["measured_at"]-(now-5))<1
    import json
    assert len(json.dumps(agent))<2048  # Store.apply_agent_snapshot payload limit


@pytest.mark.parametrize("telemetry",[None,{},{"memory_total_bytes":0,"memory_available_bytes":0},
    {"memory_total_bytes":100,"memory_available_bytes":200},{"memory_total_bytes":"8","memory_available_bytes":1},
    {"memory_total_bytes":-1,"memory_available_bytes":0},{"memory_total_bytes":True,"memory_available_bytes":0},
    {"memory_total_bytes":8.5,"memory_available_bytes":1}])
def test_invalid_or_missing_memory_is_no_data_not_zero(telemetry):
    row={"telemetry":telemetry,"telemetry_updated_at":iso(utc_now())}
    assert telemetry_memory(row) is None


# ---------------------------------------------------------------- pure calculation

def reading_for(row,now,age_of_snapshot=1,available=True):
    agent=dict(agent_rows([row])[0],observed_at=now-age_of_snapshot,source_available=available)
    return guest_reading(agent,now,180)


def test_pressure_formula_and_swap():
    now=utc_now()
    r,why=reading_for(host(total=1000*GiB//1000,available=250*GiB//1000,swap=(2*GiB,GiB//2),now=now),now)
    assert why=="guest_memory_fresh"
    assert r.pressure==pytest.approx(75.0) and r.swap==pytest.approx(75.0)
    r,_=reading_for(host(swap=(0,0),now=now),now)
    assert r.swap is None and r.swap_total==0  # no swap configured: not "0 % used", not "no data"


@pytest.mark.parametrize("kwargs,age,available,reason",[
    ({"age":600},1,True,"guest_memory_stale"),
    ({},600,True,"guest_memory_stale"),
    ({},1,False,"guest_memory_source_unavailable"),
    ({"os_name":"Windows"},1,True,"guest_memory_not_linux"),
])
def test_missing_or_stale_guest_data_gives_no_reading(kwargs,age,available,reason):
    now=utc_now()
    r,why=reading_for(host(now=now,**kwargs),now,age,available)
    assert r is None and why==reason
    assert guest_reading(None,now,180)==(None,"guest_memory_missing")


def test_memory_view_sources():
    now=utc_now()
    agent=dict(agent_rows([host(available=6*GiB,now=now)])[0],observed_at=now-1,source_available=True)
    v=memory_view("qemu",metrics(.92),agent,now,180,mapped=True)
    assert v.source=="guest" and v.ram==pytest.approx(25.0) and not v.capped and v.proxmox_ram==pytest.approx(92.0)
    v=memory_view("qemu",metrics(.92),None,now,180,mapped=True)
    assert v.source=="proxmox_fallback" and v.capped and v.ram==pytest.approx(92.0) and v.label=="RAM Proxmox (zastępczo)"
    v=memory_view("lxc",metrics(.92),None,now,180,mapped=True)
    assert v.source=="proxmox_fallback" and not v.capped  # LXC Proxmox value has no guest cache: thresholds unchanged
    v=memory_view("qemu",metrics(.92))
    assert v.source=="proxmox" and v.capped and v.label=="RAM z cache"  # unmapped: v0.3.1 behaviour


# ---------------------------------------------------------------- panel: high cache, low available, swap, missing

def test_high_cache_vm_is_ok_with_guest_pressure_and_separate_proxmox_ram(tmp_path):
    # Proxmox says 92 % (page cache counted as used); the guest has 75 % available.
    scheduler,_,_=build(tmp_path,vm_ram=.92,hosts=[host(UUID_VM,total=8*GiB,available=6*GiB)])
    state,card=detail(scheduler,VM)
    assert state=="OK"
    assert "<dt>RAM gościa (presja)</dt><dd>Sentinel," in card and "MemAvailable" in card and "dostępne 6.0 GiB z 8.0 GiB" in card and ">25%</b>" in card
    assert "<dt>RAM (Proxmox)</dt><dd>92.0%" in card and "nie wpływa na stan" in card
    assert "zastępczo" not in card
    text=get(scheduler,"/").text
    assert "0 do obserwacji, 0 krytycznych" in text and "RAM z cache" not in text


def test_low_available_memory_in_guest_is_critical(tmp_path):
    scheduler,_,_=build(tmp_path,vm_ram=.40,hosts=[host(UUID_VM,total=8*GiB,available=GiB*4//10)])
    state,card=detail(scheduler,VM)
    assert state=="CRITICAL" and "RAM gościa 95% ≥ 90%" in card
    assert "<dt>RAM (Proxmox)</dt><dd>40.0%" in card
    machines=get(scheduler,"/machines").text
    row=re.search(r'<tr class="mr ([A-Z_]+)" id="machines-fixture/qemu/801">(.*?)</tr>',machines,re.S)
    assert row.group(1)=="CRITICAL" and "95%" in row.group(2) and "95%*" not in row.group(2)
    text=get(scheduler,"/").text
    assert "KRYTYCZNE" in text and "vm-a · RAM gościa" in text and "pomiar z gościa (Sentinel)" in text


def test_swap_is_shown_separately_and_does_not_change_state(tmp_path):
    scheduler,_,_=build(tmp_path,hosts=[host(UUID_VM,available=6*GiB,swap=(2*GiB,GiB//2)),
                                        host(UUID_CT,total=GiB,available=GiB//2,swap=(0,0))])
    state,card=detail(scheduler,VM)
    assert state=="OK" and "<dt>Swap gościa</dt><dd>75.0% · " in card
    _,card=detail(scheduler,CT)
    assert "brak swapu w gościu" in card


def test_swap_not_reported_is_labelled_no_data(tmp_path):
    scheduler,_,_=build(tmp_path,hosts=[host(UUID_VM)])
    _,card=detail(scheduler,VM)
    assert "<dt>Swap gościa</dt><dd>— <span class=\"muted\">brak danych (Sentinel nie raportuje swapu)" in card


@pytest.mark.parametrize("case",["absent","stale","source_down","snapshot_old"])
def test_missing_guest_data_falls_back_to_labelled_proxmox_capped_at_warning(tmp_path,case):
    now=utc_now()
    hosts={"absent":[],"stale":[host(UUID_VM,age=900,now=now)]}.get(case,[host(UUID_VM,now=now)])
    scheduler,_,_=build(tmp_path,vm_ram=.95,hosts=hosts,source_ok=case!="source_down",
                        agents_at=now-900 if case=="snapshot_old" else None)
    state,card=detail(scheduler,VM)
    assert state=="WARNING"  # 95 % Proxmox RAM is not confirmed guest pressure
    assert "<dt>RAM Proxmox (zastępczo)</dt><dd>" in card and ">95%</b>" in card and "to nie jest potwierdzona presja pamięci gościa" in card
    assert "<dt>RAM gościa</dt><dd>—" in card and "<dt>Swap gościa</dt><dd>—" in card
    assert "RAM gościa (presja)" not in card
    machines=get(scheduler,"/machines").text
    assert "kolumna RAM pokazuje wartość Proxmox zastępczo" in machines
    text=get(scheduler,"/").text
    assert "KRYTYCZNE" not in text and "vm-a · RAM Proxmox (zastępczo)" in text
    assert "brak świeżych danych z gościa, maks. obserwacja" in text


def test_lxc_fallback_keeps_existing_thresholds(tmp_path):
    scheduler,_,_=build(tmp_path,ct_ram=.95,hosts=[])
    state,card=detail(scheduler,CT)
    assert state=="CRITICAL" and "<dt>RAM Proxmox (zastępczo)</dt>" in card


def test_unmapped_machines_unchanged(tmp_path):
    scheduler,_,_=build(tmp_path,vm_ram=.91,hosts=[host(UUID_VM)],mapping={})
    state,card=detail(scheduler,VM)
    assert state=="WARNING" and "<dt>RAM (Proxmox, z cache)</dt>" in card and "Swap" not in card


# ---------------------------------------------------------------- poll, samples, history

def test_history_uses_guest_pressure_when_measured_near_sample():
    row={"actual_state":"running","cpu":5.0,"ram":95.0,"disk":10.0}
    assert judged_machine_sample(row,"qemu","running")==State.WARNING
    assert judged_machine_sample(row,"qemu","running",guest_ram=20.0)==State.OK
    assert judged_machine_sample(row,"qemu","running",guest_ram=96.0)==State.CRITICAL
    samples=[(100.0,10.0),(200.0,20.0),(500.0,50.0)]
    assert nearest_guest(samples,250,180)==20.0
    assert nearest_guest(samples,450,180) is None  # last one too old, next one in the future
    assert nearest_guest(None,450,180) is None


def test_guest_mapping_validation_and_config(tmp_path):
    A,B="00000000-0000-0000-0000-00000000000a","00000000-0000-0000-0000-00000000000b"
    for bad in ({VM:"bad id"},{VM:"agent-vm"},{VM:A.upper()},[(VM,A),("fixture/qemu/802",A)],[(VM,A),(VM,B)],[(VM,)]):
        with pytest.raises(ValueError):
            GuestTelemetrySettings("s","https://fixture.invalid",tmp_path/"c",guest_hosts=bad)
    with pytest.raises(ValueError):
        GuestTelemetrySettings("s","https://fixture.invalid",tmp_path/"c",guest_memory_max_age=5)
    with pytest.raises(ValueError):
        GuestTelemetrySettings("s","http://fixture.invalid",tmp_path/"c")
    cfg=tmp_path/"config.toml"
    cfg.write_text(f'database = "db.sqlite"\n[guest_telemetry]\nsource_id = "s"\norigin = "https://fixture.invalid"\n'
                   f'token_file = "credentials/bms-telemetry-token"\nguest_memory_max_age = 240\n'
                   f'[guest_telemetry.guest_hosts]\n"{VM}" = "{A}"\n')
    s=load_settings(cfg).guest_telemetry
    assert dict(s.guest_hosts)=={VM:A} and s.guest_memory_max_age==240 and load_settings(cfg).sentinel is None


def test_legacy_mapping_uses_proxmox_without_reusing_old_inventory_memory(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f"""database = "db.sqlite"
[sentinel]
source_id = "fleet"
origin = "https://fixture.invalid"
token_file = "fleet-token"
[sentinel.guest_hosts]
"{VM}" = "{UUID_VM}"
""")
    legacy = load_settings(cfg).sentinel
    assert isinstance(legacy, SentinelSettings)
    scheduler, store, _ = build(tmp_path, vm_ram=.95)
    legacy_row = agent_rows([host(UUID_VM, swap=(GiB, 0))])[0]
    legacy_row.update(hostname="fixture-guest", actual_status="online",
                      last_seen_at=utc_now(), agent_version="fixture")
    store.apply_agent_snapshot(legacy.source_id, [legacy_row], utc_now())
    settings = replace(scheduler.settings, sentinel=legacy, guest_telemetry=None)
    state, card = detail(build_scheduler(settings, store), VM)
    assert state == "WARNING"
    assert "RAM Proxmox (zastępczo)" in card
    assert "RAM gościa (presja)" not in card


def test_current_panel_ignores_snapshot_from_old_host_mapping(tmp_path):
    scheduler, store, scoped = build(tmp_path, ct_ram=.95, hosts=[host(UUID_VM)])
    remapped = replace(scoped, guest_hosts={CT: UUID_VM})
    settings = replace(scheduler.settings, guest_telemetry=remapped)
    state, card = detail(build_scheduler(settings, store), CT)
    assert state == "CRITICAL"
    assert "RAM Proxmox (zastępczo)" in card
