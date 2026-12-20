"""Panel v0.3: usage thresholds, 24 h strips and sparklines from stored samples, UNKNOWN never green,
self-hosted fonts under a strict CSP."""
import re
from fastapi.testclient import TestClient
from bms.config import Settings, ProxmoxSettings
from bms.inventory import InventoryObject, usage, usage_state
from bms.models import Observation, State, utc_now
from bms.panel import PanelSettings, SECTIONS, hourly, strip, sparkline, ring, FONT_FILES
from bms.runtime import build_scheduler
from bms.services import ServiceSettings
from bms.storage import Store
from bms.web import create_app

AUTH=("operator","synthetic-long-password")
GiB=1024**3


def metrics(cpu=10.0,ram=0.5,disk=0.5):
    return {"cpu_percent":cpu,"memory_used_bytes":ram*GiB,"memory_capacity_bytes":GiB,
            "filesystem_used_bytes":disk*GiB,"filesystem_capacity_bytes":GiB,"uptime_seconds":3600}


def build(tmp_path,observations,services=(),running=(801,802,803)):
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    source=ProxmoxSettings("fixture","https://fixture.invalid","fixture@pve!monitor",tmp_path/"missing",expected_running=running)
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p),proxmox=source,services=services)
    store=Store(settings.database)
    objects=[InventoryObject(f"fixture/qemu/{n}","qemu",name) for n,name in ((801,"warm"),(802,"hot"),(803,"cool"))]
    for at,obs in observations:
        store.apply_inventory("fixture",objects,at,observations=obs)
    return build_scheduler(settings,store),store


def snapshot(warm=0.5,hot=0.5,cool=0.5,hot_disk=0.5):
    return {"fixture/qemu/801":("running",metrics(ram=warm)),"fixture/qemu/802":("running",metrics(ram=hot,disk=hot_disk)),
            "fixture/qemu/803":("running",metrics(ram=cool))}


def get(scheduler,path):
    return TestClient(create_app(scheduler),base_url="https://fixture.invalid").get(path,auth=AUTH)


# ---------------------------------------------------------------- thresholds

def test_usage_thresholds_amber_from_80_red_from_90():
    assert usage_state(79.9)==State.OK and usage_state(80)==State.WARNING
    assert usage_state(89.9)==State.WARNING and usage_state(90)==State.CRITICAL
    assert usage_state(None) is None
    assert usage({"cpu_percent":None,"memory_used_bytes":1,"memory_capacity_bytes":0}) == (None,None,None)


def test_machine_state_follows_thresholds_and_headline_counts(tmp_path):
    now=utc_now()
    scheduler,_=build(tmp_path,[(now-60,snapshot(warm=.85,hot_disk=.95,cool=.40))])
    text=get(scheduler,"/").text
    # one CRITICAL (disk 95 %) -> red headline; the 85 % one is a watch card, not in the problem list
    assert '<h1 class="CRITICAL">1 problem</h1>' in text and "1 do obserwacji" in text
    problems=text[text.index("Wymagają uwagi"):text.index('aria-label="Podsumowanie źródeł"')]
    assert "hot" in problems and "Dysk 95% ≥ 90%" in problems and "warm" not in problems
    assert "DO OBSERWACJI" in text and "KRYTYCZNE" in text and ">85%</span>" in text
    assert 'aria-label="1 z 3 obiektów sprawnych, 1 do obserwacji, 1 krytycznych, 0 bez danych"' in text
    machines=get(scheduler,"/machines").text
    assert re.search(r'<tr class="mr WARNING" id="machines-fixture/qemu/801">',machines)
    assert re.search(r'<tr class="mr CRITICAL" id="machines-fixture/qemu/802">',machines)
    assert 'class="tm lv-WARNING" title="RAM 85.0% (Proxmox, z cache gościa)"' in machines


def test_only_warnings_headline_says_to_watch(tmp_path):
    scheduler,_=build(tmp_path,[(utc_now()-60,snapshot(warm=.82))])
    text=get(scheduler,"/").text
    assert '<h1 class="WARNING">1 do obserwacji</h1>' in text and "Wymagają uwagi" not in text


def test_thresholds_never_hide_a_missing_policy(tmp_path):
    # 803 has no policy (pending -> UNKNOWN); 85 % RAM must not turn that into a mere warning
    scheduler,_=build(tmp_path,[(utc_now()-60,snapshot(cool=.85))],running=(801,802))
    text=get(scheduler,"/machines").text
    assert re.search(r'<tr class="mr UNKNOWN" id="machines-fixture/qemu/803">',text)
    assert "Czeka na politykę stanu" in text


# ---------------------------------------------------------------- 24 h strips from stored samples

def test_hourly_strip_takes_worst_state_and_grey_when_empty():
    now=1_800_000_000.0
    samples=[(now-23.5*3600,"OK"),(now-23.4*3600,"CRITICAL"),(now-10.5*3600,"OK"),(now-10.2*3600,"WARNING"),
             (now-5.5*3600,"STALE"),(now-4.5*3600,"EXPECTED_OFFLINE"),(now-60,"OK")]
    states=hourly(samples,now)
    assert len(states)==24
    assert states[0]=="CRITICAL" and states[13]=="WARNING" and states[18]=="UNKNOWN" and states[19]=="OK"
    assert states[23]=="OK" and states[1]=="NODATA"
    assert hourly([],now)==["NODATA"]*24
    html=strip(hourly([],now),"Fixture",now)
    # no data is never green and is said in words
    assert 'class="OK"' not in html and html.count('class="NODATA"')==24
    assert 'role="img" aria-label="Fixture, ostatnie 24 godziny: 24 godz. brak próbek"' in html


def test_unknown_never_green_anywhere():
    now=1_800_000_000.0
    html=strip(hourly([(now-60,"UNKNOWN"),(now-7200,"STALE")],now),"x",now)
    assert 'class="OK"' not in html and html.count('class="UNKNOWN"')==2
    svg=ring({"UNKNOWN":3},3)
    assert "#3ecf8e" not in svg and "<b>0</b>" in svg and "3 bez danych" in svg and 'class="rg UNKNOWN"' in svg and 'class="rg OK"' not in svg
    assert "#3ecf8e" not in ring({},0) and "<b>?</b>" in ring({},0) and 'class="rn cu"' not in ring({},0)


def test_machine_history_is_stored_and_drawn(tmp_path):
    now=utc_now()
    scheduler,store=build(tmp_path,[(now-5*3600,snapshot(hot=.95,hot_disk=.95)),(now-3600*2,snapshot(hot=.85)),(now-60,snapshot())])
    rows=store.object_history("machines",now-86400,"fixture/qemu/802")
    assert [round(r["ram"]) for r in rows]==[95,85,50] and rows[0]["actual_state"]=="running"
    text=get(scheduler,"/").text
    kpi=text[text.index('aria-label="Podsumowanie źródeł"'):]
    machines=kpi[:kpi.index("Kopie zapasowe")]
    bars=re.search(r'<span class="bars">(.*?)</span>',machines).group(1)
    classes=re.findall(r'<i class="([A-Z]+)"',bars)
    assert classes[18]=="CRITICAL" and classes[21]=="WARNING" and classes[23]=="OK" and classes[0]=="NODATA"
    assert "godz. krytycznie" in machines


def test_service_strip_from_samples_and_grouped_rows(tmp_path):
    services=(ServiceSettings("svc-a","srv-one","tcp","fixture.invalid",port=1),
              ServiceSettings("svc-b","srv-one","tcp","fixture.invalid",port=2),
              ServiceSettings("svc-c","srv-two","tcp","fixture.invalid",port=3))
    now=utc_now()
    scheduler,store=build(tmp_path,[(now-60,snapshot())],services=services)
    store.record("svc-a",Observation(State.CRITICAL,"service_unreachable",observed_at=now-3*3600))
    store.record("svc-a",Observation(State.OK,"tcp_connected",observed_at=now-30))
    store.record("svc-b",Observation(State.OK,"tcp_connected",observed_at=now-30))
    text=get(scheduler,"/services").text
    assert text.index(">srv-two</h2>")<text.index(">srv-one</h2>")  # svc-c never checked: UNKNOWN server first
    assert '<details class="row OK" id="services-svc-a">' in text and '<details class="row UNKNOWN" id="services-svc-c">' in text
    assert "chip" not in text and "Szczegóły kontroli" not in text  # no repeated chip list above the rows
    one=text[text.index(">srv-one</h2>"):]
    classes=re.findall(r'<i class="([A-Z]+)"',re.search(r'<span class="bars">(.*?)</span>',one).group(1))
    assert classes[20]=="CRITICAL" and classes[23]=="OK"


def test_backup_and_automation_history_recorded(tmp_path):
    store=Store(tmp_path/"db.sqlite")
    now=utc_now()
    rows=[dict(plan_id="p1",vmid=1,state="OK",reason="backup_job_completed",automation_state="OK",automation_reason="automation_completed"),
          dict(plan_id="vzdump-unplanned",vmid=0,state="UNKNOWN",reason="automation_schedule_unknown",automation_only=True,
               informational=True,automation_state="UNKNOWN",automation_reason="automation_schedule_unknown")]
    store.apply_backup_snapshot("fixture/backups",rows,now)
    assert [(r["object_id"],r["state"]) for r in store.object_history("backups",now-1)]==[("fixture/backups/p1/1","OK")]
    # informational runs never count in the automation strip
    assert [r["state"] for r in store.object_history("automation",now-1)]==["OK"]


def test_object_history_retention(tmp_path):
    store=Store(tmp_path/"db.sqlite")
    objects=[InventoryObject("fixture/qemu/1","qemu","a")]
    now=utc_now()
    store.apply_inventory("fixture",objects,now-3*86400,observations={"fixture/qemu/1":("running",metrics())})
    store.apply_inventory("fixture",objects,now-60,observations={"fixture/qemu/1":("running",metrics())})
    store.retention(now-7*86400,1000)
    assert len(store.object_history("machines",0))==1


# ---------------------------------------------------------------- sparkline

def test_sparkline_draws_thresholds_and_describes_itself():
    now=1_800_000_000.0
    points=[(now-86400+i*1800,78+i*0.25) for i in range(48)]
    svg,trend=sparkline(points,now,"WARNING","RAM","vm-x")
    assert svg.count('stroke-dasharray="3 4"')==2 and "<polyline" in svg and "<circle" in svg
    assert 'role="img" aria-label="RAM vm-x, historia od 24 h: z 78 do 90 procent"' in svg
    assert trend=="Rośnie od 24 h" and 'fill="#1a2028"' not in svg  # full day: no "no data" hatch area (hour hit areas are transparent rects)
    empty,trend=sparkline([],now,"WARNING","RAM","vm-x")
    assert "<polyline" not in empty and "Za mało danych" in empty and trend=="Za mało danych"
    assert 'aria-label="RAM vm-x: za mało danych, brak historii"' in empty


def test_sparkline_breaks_line_over_gaps():
    now=1_800_000_000.0
    points=[(now-80000,85),(now-79000,86),(now-3000,88),(now-2000,89)]
    svg,_=sparkline(points,now,"WARNING","RAM","x")
    assert svg.count("<polyline")==2


# ---------------------------------------------------------------- fonts and CSP

def test_fonts_are_self_hosted_with_strict_csp(tmp_path):
    scheduler,_=build(tmp_path,[(utc_now()-60,snapshot())])
    client=TestClient(create_app(scheduler),base_url="https://fixture.invalid")
    page=client.get("/",auth=AUTH)
    csp=page.headers["content-security-policy"]
    assert "font-src 'self'" in csp and "default-src 'none'" in csp and "script-src" not in csp
    assert "googleapis" not in page.text and "<script" not in page.text
    for name in FONT_FILES:
        assert f"/static/fonts/{name}" in page.text
        r=client.get(f"/static/fonts/{name}")
        assert r.status_code==200 and r.headers["content-type"]=="font/woff2" and r.content[:4]==b"wOF2"
    assert client.get("/static/fonts/..%2Fpanel.py").status_code==404
    assert client.get("/static/fonts/Inter-OFL.txt").status_code==404


def test_every_section_renders_and_svgs_are_labelled(tmp_path):
    scheduler,_=build(tmp_path,[(utc_now()-60,snapshot(warm=.85))])
    for key,label in SECTIONS:
        text=get(scheduler,"/"+key).text
        assert label in text
        for svg in re.findall(r'<svg[^>]*>',text):
            assert 'aria-hidden="true"' in svg or ('role="img"' in svg and "aria-label=" in svg)
        for s in re.findall(r'<span class="strip[^"]*"[^>]*>',text):
            assert "aria-label=" in s or "BEZ HISTORII" in text or "BRAK ŹRÓDŁA" in text


# ---------------------------------------------------------------- v0.3.1: honest history span

def test_trend_reports_real_span_not_24h():
    now=1_800_000_000.0
    # 18 minutes of flat readings: never "Stabilnie od 24 h"
    svg,trend=sparkline([(now-18*60+i*60,85.0) for i in range(18)],now,"WARNING","RAM","x")
    assert trend=="Za mało danych (od 18 min)" and "24 h" not in trend
    assert "Za mało danych (od 18 min)" in svg and '<rect x="0"' in svg
    # 3 hours of flat readings: real span, and the earlier 21 h are drawn as "no data"
    svg,trend=sparkline([(now-3*3600+i*60,85.0) for i in range(180)],now,"WARNING","RAM","x")
    assert trend=="Stabilnie od 3 godz." and "brak danych" in svg
    assert 'aria-label="RAM x, historia od 3 godz.: z 85 do 85 procent"' in svg
    x0=float(re.search(r'<rect x="0" y="0" width="([0-9.]+)"',svg).group(1))
    assert 275<x0<280  # 21/24 of 318 px


def test_dashboard_watch_card_never_claims_24h_with_minutes_of_history(tmp_path):
    now=utc_now()
    scheduler,_=build(tmp_path,[(now-600,snapshot(warm=.85)),(now-60,snapshot(warm=.85))])
    text=get(scheduler,"/").text
    assert "od 24 h" not in text and "Za mało danych (od 10 min)" in text


# ---------------------------------------------------------------- v0.3.1: VM RAM includes the guest cache

def test_usage_level_caps_cache_inclusive_ram():
    from bms.inventory import usage_level, ram_includes_cache
    assert usage_level(10,91,20,ram_cached=True)==State.WARNING
    assert usage_level(10,91,20)==State.CRITICAL
    assert usage_level(10,91,95,ram_cached=True)==State.CRITICAL  # disk still counts fully
    assert usage_level(None,None,None) is None
    assert ram_includes_cache("qemu") and not ram_includes_cache("lxc") and not ram_includes_cache("node")


def test_vm_ram_91_percent_from_proxmox_is_watch_with_label_not_critical(tmp_path):
    now=utc_now()
    scheduler,_=build(tmp_path,[(now-60,snapshot(hot=.91))])
    text=get(scheduler,"/").text
    assert '<h1 class="WARNING">1 do obserwacji</h1>' in text and "KRYTYCZNE" not in text
    assert "RAM z cache" in text and "z cache gościa, maks. obserwacja" in text
    assert 'class="use lv-CRITICAL"' not in text
    # the 91 % is a watch card; the usage list shows only what is not already on a card (no repetition)
    assert "Pozostałe największe zajęcie" in text and 'hot <span>· RAM z cache</span>' not in text
    machines=get(scheduler,"/machines").text
    row=re.search(r'<tr class="mr ([A-Z_]+)" id="machines-fixture/qemu/802">(.*?)</tr>',machines,re.S)
    assert row.group(1)=="WARNING" and "RAM z cache 91% ≥ 80%" in row.group(2)
    assert 'class="tm lv-WARNING" title="RAM 91.0% (Proxmox, z cache gościa)"><span class="mv lv-WARNING">91%*</span>' in row.group(2)
    detail=get(scheduler,"/machines?m=fixture/qemu/802").text
    card=re.search(r'<section class="card mdet ([A-Z_]+)" id="szczegoly"(.*?)</section>',detail,re.S)
    assert card.group(1)=="WARNING"
    assert "RAM z cache 91% ≥ 80%" in card.group(2) and "<dt>RAM (Proxmox, z cache)</dt>" in card.group(2)
    assert 'aria-label="RAM z cache 91.0% (Proxmox, z cache gościa); progi 80% i 90%"' in card.group(2) and '<span class="lbl">RAM z cache*</span>' in card.group(2)


def test_lxc_and_node_ram_thresholds_unchanged(tmp_path):
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    source=ProxmoxSettings("fixture","https://fixture.invalid","fixture@pve!monitor",tmp_path/"missing",expected_running=(901,))
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p),proxmox=source)
    store=Store(settings.database)
    objects=[InventoryObject("fixture/lxc/901","lxc","ct-a"),InventoryObject("fixture/node/n1","node","n1")]
    store.apply_inventory("fixture",objects,utc_now()-60,observations={
        "fixture/lxc/901":("running",metrics(ram=.91)),"fixture/node/n1":("online",metrics(ram=.92))})
    scheduler=build_scheduler(settings,store)
    for key in ("fixture/lxc/901","fixture/node/n1"):
        text=get(scheduler,"/machines?m="+key).text
        card=re.search(r'<section class="card mdet ([A-Z_]+)" id="szczegoly"(.*?)</section>',text,re.S)
        assert card.group(1)=="CRITICAL" and "z cache" not in card.group(2) and '<span class="lbl">RAM</span>' in card.group(2)
