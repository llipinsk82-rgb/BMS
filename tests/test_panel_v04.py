"""Panel v0.4: machine table with a separate detail panel (no row stretching), compact lists,
section titles without repetition. Server-side rendering only, no JavaScript."""
import re
from fastapi.testclient import TestClient
from bms.config import Settings, ProxmoxSettings
from bms.inventory import InventoryObject
from bms.models import Observation, State, utc_now
from bms.panel import PanelSettings, SECTIONS
from bms.runtime import build_scheduler
from bms.services import ServiceSettings
from bms.storage import Store
from bms.web import create_app

AUTH=("operator","synthetic-long-password")
GiB=1024**3


def metrics(cpu=10.0,ram=0.5,disk=0.5):
    return {"cpu_percent":cpu,"memory_used_bytes":ram*GiB,"memory_capacity_bytes":GiB,
            "filesystem_used_bytes":disk*GiB,"filesystem_capacity_bytes":GiB,"uptime_seconds":3600}


def build(tmp_path,services=()):
    p=tmp_path/"password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    source=ProxmoxSettings("fixture","https://fixture.invalid","fixture@pve!monitor",tmp_path/"missing",expected_running=(801,802))
    settings=Settings(tmp_path/"db.sqlite",panel=PanelSettings("operator",p),proxmox=source,services=services)
    store=Store(settings.database)
    objects=[InventoryObject("fixture/qemu/801","qemu","warm"),InventoryObject("fixture/lxc/802","lxc","hot"),
             InventoryObject("fixture/qemu/803","qemu","nopolicy"),InventoryObject("fixture/storage/n1/local","storage","local")]
    store.apply_inventory("fixture",objects,utc_now()-60,observations={
        "fixture/qemu/801":("running",metrics(ram=.85)),"fixture/lxc/802":("running",metrics(disk=.95)),
        "fixture/qemu/803":("running",{}),
        "fixture/storage/n1/local":("available",{"filesystem_used_bytes":.4*GiB,"filesystem_capacity_bytes":GiB})})
    for s in services:
        store.register(s.spec())
    return build_scheduler(settings,store),store


def get(scheduler,path):
    return TestClient(create_app(scheduler),base_url="https://fixture.invalid").get(path,auth=AUTH)


def rows_of(html):
    return dict(re.findall(r'<tr class="mr [^"]*" id="machines-([^"]+)">(.*?)</tr>',html,re.S))


def test_machines_are_one_table_with_the_requested_columns(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/machines").text
    heads=re.findall(r'<th scope="col"[^>]*>([^<]+)</th>',text)
    assert heads==["Nazwa","Typ","Stan","CPU","RAM","Dysk","Historia 24 h"]
    assert text.count('<table class="mtab">')==1 and len(rows_of(text))==4
    # no expandable machine cards, no detail panel and no form until a machine is selected
    assert 'class="mc' not in text and 'id="szczegoly"' not in text and "<form" not in text
    for key,row in rows_of(text).items():
        assert f'href="/machines?m={key}#szczegoly"' in row
        assert 'role="img" aria-label="'+row.split('aria-label="')[1].split('"')[0] in row  # status badge with words
        assert "ostatnie 24 godziny" in row  # 24 h strip per machine
    # problems first: CRITICAL disk, WARNING ram, UNKNOWN no policy, OK storage
    assert list(rows_of(text))==["fixture/lxc/802","fixture/qemu/801","fixture/qemu/803","fixture/storage/n1/local"]


def test_missing_and_not_applicable_values_are_never_zero(tmp_path):
    scheduler,_=build(tmp_path)
    rows=rows_of(get(scheduler,"/machines").text)
    assert rows["fixture/qemu/803"].count('class="tm none"')==3 and "0%" not in rows["fixture/qemu/803"]
    storage=rows["fixture/storage/n1/local"]
    assert storage.count('title="nie dotyczy">n/d<')==2 and 'title="Zajęte 40.0%"' in storage
    assert 'data-l="Zajęte"' in storage and 'data-l="CPU"' in rows["fixture/qemu/801"]  # phone labels
    assert "85%*" in rows["fixture/qemu/801"] and "* RAM VM z Proxmox obejmuje cache gościa" in get(scheduler,"/machines").text


def test_selected_machine_opens_a_separate_panel_and_neighbours_do_not_change(tmp_path):
    scheduler,_=build(tmp_path)
    plain=get(scheduler,"/machines").text
    text=get(scheduler,"/machines?m=fixture/qemu/803").text
    assert text.count('id="szczegoly"')==1
    panel=re.search(r'<section class="card mdet UNKNOWN" id="szczegoly".*?</section>',text,re.S).group(0)
    assert ">nopolicy</h2>" in panel and '<dl class="idl">' in panel and 'name="csrf"' in panel and "<select" in panel
    assert 'href="/machines#machines-fixture/qemu/803">Zamknij</a>' in panel
    # the panel is outside the table: rows keep one line each, nothing inside the table expands
    assert text.index('id="szczegoly"')<text.index('<table class="mtab">')
    table=text[text.index('<table class="mtab">'):text.index("</table>")]
    assert "<details" not in table and "<dl" not in table and "<form" not in table
    before,after=rows_of(plain),rows_of(text)
    for key in before:
        if key!="fixture/qemu/803":
            assert before[key]==after[key]
    assert '<tr class="mr UNKNOWN sel" id="machines-fixture/qemu/803">' in text and 'aria-current="true"' in after["fixture/qemu/803"]


def test_unknown_or_oversized_selection_is_ignored_safely(tmp_path):
    scheduler,_=build(tmp_path)
    r=get(scheduler,"/machines?m=fixture/qemu/999")
    assert r.status_code==200 and "Nie znaleziono wybranej maszyny" in r.text and "mdet" not in r.text.split("</style>")[1]
    r=get(scheduler,"/machines?m="+"x"*500)
    assert r.status_code==200 and 'id="szczegoly"' not in r.text
    r=get(scheduler,'/machines?m=<script>alert(1)</script>')
    assert r.status_code==200 and "<script>" not in r.text and "alert(1)" not in r.text
    assert 'id="szczegoly"' not in get(scheduler,"/services?m=fixture/qemu/801").text


def test_policy_form_in_panel_keeps_csrf_and_returns_to_the_machine(tmp_path):
    scheduler,store=build(tmp_path)
    client=TestClient(create_app(scheduler),base_url="https://fixture.invalid",headers={"origin":"https://fixture.invalid"})
    csrf=re.search(r'name="csrf" value="([^"]+)"',client.get("/machines?m=fixture/qemu/803",auth=AUTH).text).group(1)
    data={"csrf":"wrong","object_id":"fixture/qemu/803","expected_state":"running"}
    assert client.post("/machine-policy",data=data,auth=AUTH).status_code==403
    data["csrf"]=csrf
    r=client.post("/machine-policy",data=data,auth=AUTH,follow_redirects=False)
    assert r.status_code==303 and r.headers["location"]=="/machines?m=fixture/qemu/803#szczegoly"
    assert [x["expected_state"] for x in store.inventory("fixture") if x["object_id"]=="fixture/qemu/803"]==["running"]
    # config-owned policy: no form in the panel
    panel=client.get("/machines?m=fixture/qemu/801",auth=AUTH).text
    assert "<form" not in panel and "Polityka ustawiona w konfiguracji" in panel


def test_dashboard_links_open_the_machine_panel(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/").text
    assert 'href="/machines?m=fixture/lxc/802#szczegoly"' in text  # attention row (CRITICAL disk)
    assert 'href="/machines?m=fixture/qemu/801#szczegoly"' in text  # watch card (RAM with cache)
    # row anchors are only used by the hero flags (v2); every other dashboard link still opens the detail panel
    anchors=re.findall(r'<a ([^>]*)href="/machines#machines-',text)
    assert text.count("/machines#machines-")==len(anchors) and all(a.startswith('class="flag ') for a in anchors)


def test_section_pages_have_one_title_and_no_repeated_problem_card(tmp_path):
    services=(ServiceSettings("svc-a","srv-one","tcp","fixture.invalid",port=1),)
    scheduler,store=build(tmp_path,services)
    store.record("svc-a",Observation(State.CRITICAL,"service_unreachable",observed_at=utc_now()-30))
    for key,label in SECTIONS:
        r=get(scheduler,"/"+key)
        body=r.text.split("</style>")[1]
        assert r.status_code==200 and "<script" not in r.text and "default-src 'none'" in r.headers["content-security-policy"]
        if key=="dashboard":
            assert "Wymagają uwagi" in body
            continue
        assert "Wymagają uwagi" not in body
        assert len(re.findall(r"<h1[ >]",body))==1 and re.search(r'<h1 class="(ph|ptitle)">'+re.escape(label)+"</h1>",body)
    assert 'class="kn"' not in get(scheduler,"/machines").text.split("</style>")[1]


def test_list_rows_are_compact_and_details_stay_inside_their_row(tmp_path):
    services=(ServiceSettings("svc-a","srv-one","tcp","fixture.invalid",port=1),
              ServiceSettings("svc-b","srv-two","tcp","fixture.invalid",port=2))
    scheduler,_=build(tmp_path,services)
    text=get(scheduler,"/services").text
    body=text.split("</style>")[1]
    # each server is a full-width card (no multi-column grid whose rows would stretch)
    assert 'class="cols"' not in body and len(re.findall(r'<section class="card[^"]*" aria-label="Usługi srv-',body))==2
    assert len(re.findall(r'<details class="row [A-Z_]+" id="services-svc-[ab]"><summary>.{0,200}<span class="nb">',body,re.S))==2


def test_dashboard_usage_list_does_not_repeat_watch_cards(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/").text
    usage=text[text.index("Pozostałe największe zajęcie"):]
    usage=usage[:usage.index("</section>")]
    # warm RAM 85 % and hot disk 95 % have watch cards; the list must not show them again
    assert "warm <span>· RAM z cache" not in usage and "hot <span>· dysk" not in usage
    assert text.count("DO OBSERWACJI")==1 and text.count("KRYTYCZNE")==1


def _dash_fixture(tmp_path):
    scheduler,_=build(tmp_path)
    return get(scheduler,"/").text,get(scheduler,"/machines").text


def test_dashboard_resource_cards_share_one_equal_height_grid(tmp_path):
    text,_=_dash_fixture(tmp_path)
    box=text[text.index('<div class="watchbox span">'):]
    grid=box[box.index('<div class="watch">'):]
    # every resource card (and the usage list) is a tile of one grid, not a loose flex child with its own height
    assert text.count('<div class="watch">')==1 and grid.count('<section class="card')>=2
    assert "align-items:stretch" in text and ".watch>.card{display:flex;flex-direction:column}" in text
    assert 'class="card sumrow span"' in text  # source summary is a compact strip, not a tall side column
    assert "min-height:2.8em" in text  # two-line meta slot keeps every card of a row the same height


def test_dashboard_counter_and_resource_cards_are_labelled_as_different_units(tmp_path):
    text,_=_dash_fixture(tmp_path)
    # hero counts objects; cards count resources (warm: RAM 85 %, hot: disk 95 %)
    assert "1 do obserwacji" in text and "2 odczyty · 2 obiekty" in text
    assert "jeden obiekt może mieć kilka kart" in text


def test_watch_card_value_and_machine_table_use_the_same_reading(tmp_path):
    scheduler,store=build(tmp_path)
    dash=get(scheduler,"/").text
    table=get(scheduler,"/machines").text
    row=store.inventory("fixture")
    at=next(r["observed_at"] for r in row if r["object_id"]=="fixture/lxc/802")
    from bms.panel import hhmm
    hot=rows_of(table)["fixture/lxc/802"] if "fixture/lxc/802" in rows_of(table) else next(v for k,v in rows_of(table).items() if "802" in k)
    assert '<span class="mv lv-CRITICAL">95%</span>' in hot
    card=dash[dash.index("hot · Dysk"):]
    card=card[:card.index("</section>")]
    assert ">95%</span>" in card and f"odczyt {hhmm(at)}" in card


# ---- summary counts, closed incidents, narrow hero, gap labels (PR #25 follow-up)

def _item(section,key,state,reason):
    from bms.panel import Item
    return Item(section,key,key,"plan",state,reason,1.0,[])


def test_disabled_plans_are_not_counted_as_successful(tmp_path):
    from bms.panel import counts_of, kpi
    items=[_item("backups","a","OK","backup_present"),_item("backups","b","EXPECTED_OFFLINE","backup_disabled"),
           _item("backups","c","CRITICAL","backup_missed")]
    assert counts_of(items)=={"OK":1,"CRITICAL":1}
    html=kpi("backups",items,True,"")
    assert '>1<small>z 2 w terminie · wyłączone: 1<' in html
    auto=[_item("automation","a","EXPECTED_OFFLINE","automation_disabled")]
    assert counts_of(auto)=={}
    html=kpi("automation",auto,True,"")
    assert "—<small>wyłączone: 1<" in html and "wykonanych" not in html


def test_expected_offline_machines_keep_counting_as_intended(tmp_path):
    from bms.panel import counts_of
    assert counts_of([_item("machines","m","EXPECTED_OFFLINE","expected_offline")])=={"OK":1}


def test_closed_incident_is_distinct_but_keeps_its_severity(tmp_path):
    from bms.panel import event_items, row
    base={"id":1,"check_id":"svc","state":"CRITICAL","reason":"service_unreachable","opened_at":10.0,
          "suppressed_by":None,"delivery_state":"SENT"}
    active=row(event_items([dict(base,closed_at=None)])[0],100.0)
    closed=row(event_items([dict(base,closed_at=50.0)])[0],100.0)
    assert 'class="row CRITICAL"' in active and 'b CRITICAL' in active
    assert 'row HISTORY closed' in closed and 'b CRITICAL' not in closed and 'row CRITICAL' not in closed
    assert "zamknięty · był: Krytyczny" in closed and "Krytyczny" in closed


def test_hero_subtitle_wraps_on_narrow_screens_and_gap_label_is_explicit(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/").text
    assert ".hero .sub{" in text and "white-space:normal" in text.split(".hero .sub{")[1].split("}")[0]
    assert "LUKA</span>" not in text


def test_gap_and_closed_incident_descriptions_wrap_instead_of_ellipsis(tmp_path):
    scheduler,_=build(tmp_path)
    css=get(scheduler,"/settings").text
    rule=css.split(".row.gap .sub,.row.closed .sub{")[1].split("}")[0]
    assert "white-space:normal" in rule and "overflow:visible" in rule and "text-overflow:clip" in rule
