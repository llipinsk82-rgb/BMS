"""Panel "v2 premium" redesign: markup contracts of the shared design system.
Presentation only: no script, CSP untouched, accessibility texts and PR #25 states preserved."""
import re
from fastapi.testclient import TestClient
from bms.models import utc_now
from bms.panel import (HEADERS, SECTIONS, USAGE_WARNING, Item, kpi, machine_filter, pill, ring, sparkline, icon, ICONS)
from bms.panel_style import CSS
from test_panel_v04 import build, get


def test_no_script_anywhere_and_csp_is_exactly_the_old_one(tmp_path):
    scheduler,_=build(tmp_path)
    for key,_label in SECTIONS:
        r=get(scheduler,"/"+key)
        assert r.status_code==200 and "<script" not in r.text.lower() and "javascript:" not in r.text.lower()
        assert r.headers["content-security-policy"]==("default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; "
                                                       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
    assert HEADERS["Content-Security-Policy"]==r.headers["content-security-policy"]


def test_stylesheet_loads_nothing_remote_and_honours_reduced_motion():
    assert "http://" not in CSS and "https://" not in CSS and "url(data:" not in CSS and "url(\"data:" not in CSS and "@import" not in CSS
    assert "url(" in CSS and all(u.startswith("/static/fonts/") for u in re.findall(r"url\(([^)]+)\)",CSS))
    reduced=CSS.split("@media(prefers-reduced-motion:reduce){")[1]
    assert "animation:none!important" in reduced and "transition:none!important" in reduced
    # every entrance animation is declared only inside the no-preference block
    outside=CSS.split("@media(prefers-reduced-motion:no-preference){")[0]
    assert not re.search(r"(?<!@keyframes )\banimation:",outside.replace("@keyframes",""))


def test_modern_features_are_progressive_enhancement_only():
    # :has() filter and ::details-content live behind @supports; the @property only registers a counter
    assert "@supports selector(:has(*))" in CSS and "@supports selector(::details-content)" in CSS
    assert CSS.index(".filter{display:none")<CSS.index("@supports selector(:has(*))")
    assert "@property --n" in CSS and ".rn.cu{counter-reset:n var(--n);--n:var(--t)}" in CSS  # static final value by default


def test_tokens_threshold_tick_and_contrast_of_dim_text():
    from bms.inventory import USAGE_WARNING as warn
    assert f"--tick:{warn:.0f}%" in CSS
    for token in ("--line2:rgba(255,255,255,.14)","rgba(255,255,255,.05)","rgba(255,255,255,.018)","--r-card:18px","--r-ctl:12px"):
        assert token in CSS
    def lum(h):
        h=h.lstrip("#");c=[int(h[i:i+2],16)/255 for i in (0,2,4)]
        c=[x/12.92 if x<=.03928 else ((x+.055)/1.055)**2.4 for x in c]
        return .2126*c[0]+.7152*c[1]+.0722*c[2]
    dim=re.search(r"--dim:(#[0-9a-f]{6})",CSS).group(1)
    ratio=(lum(dim)+.05)/(lum("#161a20")+.05)  # on a card surface
    assert ratio>=4.5,ratio


def test_ring_is_one_circle_per_colour_with_pathlength_and_a_static_number():
    svg=ring({"OK":46,"WARNING":2},48)
    assert svg.count('pathLength="100"')==2 and 'stroke-dasharray="100.00 100"' in svg
    assert re.search(r'<svg width="128"[^>]*role="img" aria-label="46 z 48 obiektów sprawnych, 2 do obserwacji',svg)
    assert '<span class="rn cu" aria-hidden="true" style="--t:46"><b>46</b>' in svg  # static text is there without @property
    only=ring({"OK":5},5)
    assert only.count('pathLength="100"')==1 and 'class="rg OK"' in only


def test_sparkline_has_gradient_area_marks_and_hourly_tooltips():
    now=1_800_000_000.0
    points=[(now-86400+i*1800,78+i*0.25) for i in range(48)]
    svg,_=sparkline(points,now,"WARNING","RAM","vm-x")
    assert svg.count("<linearGradient")==1 and 'fill="url(#sg' in svg and 'class="ar"' in svg and 'stroke-linecap="round"' in svg
    assert svg.count('class="sp-hit"')==24 and re.search(r"<title>1 h temu · \d+%</title>",svg) and "<title>24 h temu" in svg
    assert svg.count('stroke-dasharray="3 4"')==2  # 80 / 90 % lines kept
    assert 'r="2.6"' in svg  # hours at or above 80 % are marked
    ok,_=sparkline([(now-86400+i*1800,40) for i in range(48)],now,"OK","CPU","vm-x")
    assert 'r="2.6"' not in ok and '#f5a524" stroke-opacity' in ok  # below the threshold: no marks, threshold lines stay


def test_pill_is_the_only_status_label_component_and_keeps_screen_reader_text():
    html=pill("GAP","BRAK ŹRÓDŁA","Luka monitoringu: źródło nieskonfigurowane, brak odczytu")
    assert html=='<span class="pill GAP" role="img" aria-label="Luka monitoringu: źródło nieskonfigurowane, brak odczytu"><i></i>BRAK ŹRÓDŁA</span>'
    for kind in ("OK","WARNING","CRITICAL","UNKNOWN","CLOSED","DISABLED","GAP"):
        assert f".pill.{kind}" in CSS
    for svg in (icon(name) for name in ICONS):
        assert 'aria-hidden="true"' in svg and "http" not in svg


def test_kpi_tile_has_icon_pill_label_number_footnote_and_unchanged_counts():
    def item(key,state,reason):
        return Item("backups",key,key,"plan",state,reason,1_800_000_000.0,[])
    html=kpi("backups",[item("a","OK","backup_present"),item("b","EXPECTED_OFFLINE","backup_disabled"),item("c","CRITICAL","backup_missed")],True,"")
    assert '<span class="ico' in html and '<span class="pill CRITICAL"><i></i>Krytyczny</span>' in html and 'class="fn">odczyt ' in html
    assert '<span class="kn">Kopie zapasowe</span><span class="big CRITICAL">1<small>z 2 w terminie · wyłączone: 1</small></span></span>' in html
    off=kpi("backups",[item("a","EXPECTED_OFFLINE","backup_disabled")],True,"")
    assert 'class="pill DISABLED"' in off and "—<small>wyłączone: 1<" in off
    gap=kpi("backups",[],False,"")
    assert 'class="pill GAP" role="img" aria-label="Luka monitoringu: źródło nieskonfigurowane, brak odczytu"' in gap and "BRAK ŹRÓDŁA" in gap


def test_hero_keeps_state_text_and_gets_an_accent_in_the_worst_state_colour(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/").text
    assert re.search(r'<section class="card hero span" aria-label="Stan ogólny: [^"]+"><i class="acc (CRITICAL|WARNING|UNKNOWN|OK)" aria-hidden="true"></i><div class="ringbox">',text)
    assert '<span class="live' in text and "<h1 class=" in text


def test_machines_page_has_the_css_only_filter_and_type_icons(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/machines").text
    assert 'id="f-all" checked' in text and 'id="f-warn"' in text and 'for="f-warn">Do obserwacji <b>3</b>' in text  # 802, 801, 803
    assert "<form" not in text and "<script" not in text
    assert text.count('class="ico sm')==4  # one type icon per machine row
    items=[Item("machines","k","k","VM","OK",None,1.0,[])]
    bar,none=machine_filter(items)
    assert "Do obserwacji <b>0</b>" in bar and "fempty" in none  # empty-filter message exists only when nothing is watched


def test_selected_machine_detail_keeps_everything_and_adds_pill_and_sparklines(tmp_path):
    now=utc_now()
    scheduler,store=build(tmp_path)
    text=get(scheduler,"/machines?m=fixture/qemu/803").text
    panel=re.search(r'<section class="card mdet UNKNOWN" id="szczegoly".*?</section>',text,re.S).group(0)
    assert 'class="pill UNKNOWN"' in panel and 'role="img" aria-label="Brak danych"' in panel and 'name="csrf"' in panel
    assert 'href="/machines#machines-fixture/qemu/803">Zamknij</a>' in panel


def test_meters_scale_with_a_css_variable_and_missing_data_is_never_a_full_or_empty_bar(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/machines").text
    assert 'style="--w:0.85"' in text and "width:0%" not in text and '--w:0.00' not in text
    assert ".track i{" in CSS and "transform:scaleX(var(--w" in CSS and ".track::after" in CSS


def test_row_subtitles_wrap_so_disabled_backup_plans_stay_readable():
    rule=re.search(r"\n\.sub\{([^}]*)\}",CSS).group(1)
    assert "white-space:normal" in rule and "overflow:visible" in rule and "text-overflow:clip" in rule and "ellipsis" not in rule
    assert "text-overflow:ellipsis" not in CSS.split(".sub{")[1].split("}")[0]


def test_settings_cards_stretch_to_one_height():
    assert ".cols>.card{height:100%}" in CSS and "grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;align-items:stretch" in CSS


def test_detail_sparklines_only_for_resources_at_or_above_the_threshold(tmp_path):
    from bms.panel import detail_resources, get_machines
    now=utc_now()
    scheduler,store=build(tmp_path)
    machines={r["object_id"]:r for r in get_machines(scheduler,now)}
    # RAM 85 % but a single stored sample: the card says so, no sparkline is drawn
    block=detail_resources(store,machines["fixture/qemu/801"],now)
    assert 'class="res"' in block and 'class="dsp"' not in block and "Za mało danych" in block
    low=detail_resources(store,machines["fixture/storage/n1/local"],now)  # 40 %: below the threshold
    assert 'class="dsp"' not in low


def test_tablet_table_keeps_a_readable_name_column():
    block=CSS.split("@media(min-width:700px) and (max-width:1019px){")[1].split("\n}")[0]
    assert ".mtab .mn{min-width:210px}" in block and "td.mk{display:none}" in block


# ---------------------------------------------------------------- r2: alignment pass

CSP_BYTES=b"default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"


def test_no_response_contains_a_script_and_csp_is_byte_for_byte_unchanged(tmp_path):
    scheduler,_=build(tmp_path)
    client=TestClient(__import__("bms.web",fromlist=["create_app"]).create_app(scheduler),base_url="https://fixture.invalid")
    from test_panel_v04 import AUTH
    paths=["/"+k for k,_ in SECTIONS]+["/","/machines?m=fixture/qemu/801","/machines?m=nope","/nonexistent"]
    for path in paths:
        r=client.get(path,auth=AUTH)
        assert b"<script" not in r.content.lower() and b"javascript:" not in r.content.lower() and b" onclick" not in r.content.lower()
        assert r.headers["content-security-policy"].encode()==CSP_BYTES
    denied=client.get("/")  # 401 path
    assert denied.status_code==401 and denied.headers["content-security-policy"].encode()==CSP_BYTES and b"<script" not in denied.content
    assert HEADERS["Content-Security-Policy"].encode()==CSP_BYTES


def test_compact_sparkline_is_labelled_has_hit_areas_and_no_threshold_lines():
    now=1_800_000_000.0
    svg,_=sparkline([(now-86400+i*1800,5+i%7) for i in range(48)],now,"OK","CPU","vm-x",compact=True)
    assert svg.startswith('<svg class="spk" width="132" height="34"') and 'role="img" aria-label="CPU vm-x, historia od 24 h' in svg
    assert 'stroke-dasharray="3 4"' not in svg and svg.count('class="sp-hit"')==24 and 'class="ln"' in svg and 'class="ar"' in svg
    assert 'r="2"' not in svg  # nothing at or above 80 %: no markers
    hot,_=sparkline([(now-86400+i*1800,70+i) for i in range(48)],now,"CRITICAL","CPU","vm-y",compact=True)
    assert 'r="2" fill="#' in hot and "<title>1 h temu · 117%" not in hot and re.search(r"<title>\d+ h temu · 9\d%</title>",hot)
    none,_=sparkline([],now,"OK","CPU","vm-z",compact=True)
    assert "brak danych" in none and "<polyline" not in none and 'aria-label="CPU vm-z: za mało danych, brak historii"' in none


def test_every_machine_row_and_dashboard_list_entry_has_a_sparkline(tmp_path):
    now=utc_now()
    scheduler,store=build(tmp_path)
    machines=get(scheduler,"/machines").text
    rows=re.findall(r'<tr class="mr [^"]*" id="machines-[^"]+">(.*?)</tr>',machines,re.S)
    assert len(rows)==4 and all('<td class="h24"><span class="sp" title="' in r and '<svg class="spk"' in r for r in rows)
    storage=[r for r in rows if "Zajęte" in r][0]
    assert 'aria-label="Zajęte ' in storage  # storage uses its own metric
    # a machine without stored history shows the existing no-data style, not an empty gap
    assert all("brak danych" in r or "historia od" in r for r in rows)
    dash=get(scheduler,"/").text
    block=dash[dash.index('<h2 class="cap">Maszyny'):]
    assert block.count('class="line ml ')==4 and block.count('<svg class="spk"')>=4
    assert 'href="/machines?m=fixture/qemu/801#szczegoly"' in block


def test_hero_flags_only_for_warning_and_critical_machines(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/").text
    flags=re.search(r'<div class="flags" role="group" aria-label="Maszyny do obserwacji">(.*?)</div></div></section>',text,re.S).group(1)
    items=re.findall(r'<a class="flag (\w+)" href="([^"]+)" aria-label="([^"]+)"><i aria-hidden="true">(.)</i>([^<]+)</a>',flags)
    assert [i[0] for i in items]==["CRITICAL","WARNING"]  # 802 (disk 95 %), 801 (RAM 85 %); 803 has no data and is not flagged
    crit,warn=items
    assert crit[1]=="/machines#machines-fixture/lxc/802" and crit[4]=="hot · dysk 95%" and crit[3]=="✕"
    assert warn[1]=="/machines#machines-fixture/qemu/801" and warn[4]=="warm · RAM 85% (z cache)" and warn[3]=="!"
    assert crit[2]=="hot · dysk 95%, Krytyczny" and "prognoz" not in text.lower() and "pełny za" not in text
    for _cls,href,*_ in items:  # every flag targets an existing row id
        assert f'id="{href.split("#")[1]}"' in get(scheduler,"/machines").text
    assert ".mtab tr:target{" in CSS


def test_flag_text_uses_existing_labels_and_falls_back_to_the_state():
    from bms.panel import flag_text
    assert flag_text("hub",("Dysk",88.0,False),"WARNING")=="hub · dysk 88%"
    assert flag_text("os2",("RAM z cache",93.0,True),"WARNING")=="os2 · RAM 93% (z cache)"
    assert flag_text("a",("RAM gościa",91.0,False),"CRITICAL")=="a · RAM gościa 91%"
    assert flag_text("b",None,"CRITICAL")=="b · Krytyczny"


def test_detail_resources_have_trend_ram_note_and_thresholds_but_no_forecast(tmp_path):
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/machines?m=fixture/qemu/801").text
    block=re.search(r'<div class="res".*?</p></div>(?=<div class="mf")',text,re.S)
    assert block is not None
    g=block.group(0)
    assert "<dt>RAM (Proxmox, z cache)</dt>" in g and "Progi: obserwacja od 80%, krytyczny od 90%." in g and "Za mało danych" in g
    assert "prognoz" not in text.lower() and "pełny za" not in text


def test_entrance_stagger_is_capped_and_bounded():
    assert ".mtab tbody tr:nth-child(12)" in CSS and ".mtab tbody tr:nth-child(13)" not in CSS
    delays=[int(d) for d in re.findall(r"animation-delay:(\d+)ms",CSS)]
    assert max(delays)<=330  # rows: 11 x 30 ms; cards: 6 x 50 ms
    # longest chain: delay + duration stays under 1.6 s
    assert max(delays)/1000+.5<1.6 and ".9s .35s" in CSS and "animation:ring .9s .25s" in CSS


def test_row_link_overlay_does_not_hide_sparkline_tooltips_for_mouse_users():
    assert ".mtab .mn a::after{content:\"\";position:absolute;inset:0}" in CSS
    assert "@media(hover:hover) and (pointer:fine){.mtab .sp{position:relative;z-index:1}}" in CSS


def test_watch_card_title_wraps_so_the_ram_qualifier_is_never_truncated(tmp_path):
    """PR #25 requires 'RAM z cache' to stay fully visible: the title wraps to two lines (no nowrap/ellipsis)
    and the big percentage keeps its width (flex:none) instead of being squeezed or overlapping the title."""
    rule=re.search(r"\n\.wh \.wt\{([^}]*)\}",CSS).group(1)
    assert "white-space:normal" in rule and "overflow:visible" in rule and "overflow-wrap:anywhere" in rule
    assert "nowrap" not in rule and "ellipsis" not in rule and "overflow:hidden" not in rule
    assert "line-height:1.4" in rule and "padding:11px 0" in rule      # 44 px touch target kept for a one-line title
    assert re.search(r"\n\.wv\{flex:none;",CSS)
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/").text
    title=re.search(r'<a class="wt"[^>]*>([^<]*RAM[^<]*)</a>',text).group(1)
    assert title.endswith("· RAM z cache")                              # the qualifier is in the markup, whole


def test_detail_panel_unified_scale_and_resource_cards(tmp_path):
    """Presentation: one "Zasoby" card per resource (value, meter, trend, absolute figures), identity grid on the shared
    scale (muted 12.5 px labels, bolder 14 px values), resources wider than identity at desktop widths."""
    scheduler,_=build(tmp_path)
    text=get(scheduler,"/machines?m=fixture/qemu/801").text
    assert '<h3 class="rh">Zasoby</h3>' in text and text.count('class="rc ')==3
    assert re.search(r'<span class="lbl">RAM z cache\*</span>',text)
    assert re.search(r"\.db dt\{font-size:12\.5px;[^}]*color:var\(--muted\)\}",CSS)
    assert re.search(r"\.db dd\{font-size:14px;[^}]*font-weight:600;color:var\(--text\)\}",CSS)
    assert ".db{grid-template-columns:minmax(0,1.6fr) minmax(0,1fr)" in CSS and ".dgrid" not in CSS and ".dc" not in CSS


def test_hero_flag_link_box_is_44px_while_the_pill_stays_compact():
    rule=re.search(r"\n\.flag\{([^}]*)\}",CSS).group(1)
    assert "min-height:44px" in rule and "isolation:isolate" in rule
    pill=re.search(r"\n\.flag::before\{([^}]*)\}",CSS).group(1)
    assert "inset:6px 0" in pill and "z-index:-1" in pill          # visible pill = 44 - 2 x 6 = 32 px
    assert "min-height:32px" not in CSS


def _detail_panel(scheduler,key):
    text=get(scheduler,"/machines?m="+key).text
    return re.search(r'<section class="card mdet [A-Z_]+" id="szczegoly".*?</section>',text,re.S).group(0)


def test_detail_panel_shows_each_resource_and_the_thresholds_once(tmp_path):
    """De-duplication regression: one value per resource (801: RAM 85 % with cache, CPU/disk from the fixture) and one
    thresholds line; no PROGI tile / "Progi" row and no CPU/RAM/Dysk rows in the identity key/value grid."""
    scheduler,_=build(tmp_path)
    for key in ("fixture/qemu/801","fixture/lxc/802","fixture/qemu/803","fixture/storage/n1/local"):
        panel=_detail_panel(scheduler,key)
        values=re.findall(r'<b class="mv[^"]*">(\d+%)</b>',panel)
        labels=re.findall(r'<span class="lbl">([^<]+)</span>',panel)
        assert len(labels)==len(set(labels)) and len(values)<=len(labels)          # one card per resource
        assert panel.count("Progi")==1 and panel.count("obserwacja od 80%, krytyczny od 90%")==1
        assert "<dt>Progi</dt>" not in panel and 'class="dc' not in panel and 'class="meters"' not in panel
        ident=re.search(r'<dl class="idl">(.*?)</dl>',panel,re.S).group(1)
        for gone in ("<dt>CPU</dt>","<dt>RAM","<dt>Dysk</dt>","<dt>Storage</dt>","<dt>Swap"):
            assert gone not in ident
        assert "<dt>Identyfikator</dt>" in ident and "<dt>Odczyt</dt>" in ident
    p801=_detail_panel(scheduler,"fixture/qemu/801")
    assert p801.count(">85%</b>")==1 and p801.count("Zasoby")==2   # heading + aria-label of the group
    assert p801.count("<dt>RAM (Proxmox, z cache)</dt>")==1 and "Źródło:" not in p801
    storage=_detail_panel(scheduler,"fixture/storage/n1/local")
    assert storage.count('class="rc ')==1 and '<span class="lbl">Zajęte</span>' in storage and ">40%</b>" in storage


def _seed_outbox(store,states):
    now=utc_now()
    with store.connection() as db:
        db.execute("PRAGMA foreign_keys=OFF")  # fixture rows only: outbox state is what the panel reads
        for i,state in enumerate(states,1):
            db.execute("INSERT INTO notification_outbox(incident_id,event,created_at,state,next_attempt) VALUES(?,?,?,?,?)",(i,"OPEN",now,state,now))


def _rows(store):
    with store.connection() as db:
        return db.execute("SELECT id,state,attempts FROM notification_outbox ORDER BY id").fetchall()


def test_settings_shows_failed_and_uncertain_outbox_counts_read_only(tmp_path):
    scheduler,store=build(tmp_path)
    text=get(scheduler,"/settings").text
    assert "Nieudane powiadomienia" in text and "Dostarczenie niepewne" in text
    assert re.search(r'Nieudane powiadomienia</span><span class="ob">0</span>',text)
    _seed_outbox(store,["FAILED","FAILED","UNCERTAIN","SENT"])
    snap=lambda:[tuple(r) for r in _rows(store)]
    before=snap()
    text=get(scheduler,"/settings").text
    assert re.search(r'Nieudane powiadomienia</span><span class="WARNING ob">2</span>',text)
    assert re.search(r'Dostarczenie niepewne</span><span class="WARNING ob">1</span>',text)
    assert "nie będzie ponawiana" in text and "<script" not in text
    assert before==snap()


def test_settings_outbox_read_failure_is_unknown_not_zero(tmp_path,monkeypatch):
    from bms import panel
    scheduler,_=build(tmp_path)
    def boom(self):
        import sqlite3
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr("bms.delivery.Outbox.channel_status",boom)
    text=get(scheduler,"/settings").text
    assert re.search(r'Nieudane powiadomienia</span><span>brak danych</span>',text) and 'ob">0<' not in text


def test_machine_table_name_links_have_a_44px_touch_target_without_growing_the_row():
    """Accessibility: the name link box is >= 44 px high (12 px padding + 20 px min-height) and the negative margin
    returns that space, so row height and the >= 900 px layout are unchanged. The row-wide ::after hit area stays."""
    rule=re.search(r"\.mtab \.mn a\{([^}]*)\}",CSS.split("44 px touch target",1)[1]).group(1)
    pad=int(re.search(r"padding-block:(\d+)px",rule).group(1)); neg=int(re.search(r"margin-block:-(\d+)px",rule).group(1))
    base=int(re.search(r"\.mtab \.mn a\{[^}]*min-height:(\d+)px",CSS).group(1))
    assert base+2*pad>=44 and neg==pad and "min-width:44px" in rule
    assert '.mtab .mn a::after{content:"";position:absolute;inset:0}' in CSS
