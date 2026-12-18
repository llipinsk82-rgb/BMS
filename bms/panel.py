"""Authenticated, server-rendered Polish operator panel. No arbitrary target execution."""
import base64
import binascii
from dataclasses import dataclass
from datetime import datetime
import hmac
from html import escape
import ipaddress
from pathlib import Path
import secrets
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, PlainTextResponse
from .models import State, utc_now, validate_id
from .inventory import machine_state
from .adapters.sentinel import assess_agent

SECTIONS=(("dashboard","Pulpit"),("machines","Maszyny"),("backups","Kopie zapasowe"),
          ("services","Usługi"),("sentinel","Sentinel"),("automation","Automatyzacje"),
          ("events","Zdarzenia"),("settings","Ustawienia"))
LABELS={"OK":"Sprawny","WARNING":"Ostrzeżenie","CRITICAL":"Krytyczny","UNKNOWN":"Brak danych",
        "STALE":"Dane nieaktualne","MAINTENANCE":"Konserwacja","EXPECTED_OFFLINE":"Planowo wyłączony",
        "NOT_VERIFIED":"Niezweryfikowane","PRESENT":"Obecna","MISSING":"Brak","FAILED":"Niepowodzenie",
        "RUNNING":"W trakcie","online":"Online","offline":"Offline","running":"Uruchomiona",
        "stopped":"Zatrzymana","pending":"Oczekuje na politykę","any":"Dowolny stan"}
REASONS={"no_observation":"Nie wykonano jeszcze kontroli.","observation_stale":"Ostatni odczyt jest nieaktualny.",
         "policy_pending":"Nie określono oczekiwanego stanu.","source_unavailable":"Źródło danych niedostępne.",
         "source_credentials_unavailable":"Nie skonfigurowano dostępu do źródła.",
         "http_content_mismatch":"Nieprawidłowa treść odpowiedzi HTTP.","http_status_mismatch":"Nieoczekiwany kod HTTP.",
         "backup_task_attribution_unknown":"Nie można przypisać zadania do harmonogramu.",
         "backup_source_unavailable":"Źródło kopii niedostępne.","sentinel_source_unavailable":"Brak odczytu z Hubu.",
         "unexpected_machine_state":"Stan niezgodny z oczekiwaniem.","expected_state":"Stan zgodny z oczekiwaniem.",
         "http_contract_met":"Odpowiedź HTTP zgodna z oczekiwaniem.","tcp_connected":"Połączenie TCP nawiązane.",
         "tls_verified":"Certyfikat TLS zweryfikowany.","dns_resolved":"Nazwa DNS rozwiązana zgodnie z oczekiwaniem.",
         "service_unreachable":"Usługa nieosiągalna.","service_timeout":"Przekroczono czas odpowiedzi.",
         "tls_verification_failed":"Weryfikacja TLS nie powiodła się.","tls_expiry_unknown":"Nieznana data wygaśnięcia certyfikatu.",
         "dns_no_addresses":"Nazwa DNS nie zwraca adresów.","dns_address_mismatch":"DNS zwraca nieoczekiwane adresy.",
         "service_ca_unavailable":"Brak pliku CA dla kontroli.","http_response_too_large":"Odpowiedź HTTP zbyt duża do oceny.",
         "service_contract_error":"Błąd wykonania kontroli.","backup_observation_stale":"Odczyt kopii jest nieaktualny.",
         "sentinel_snapshot_stale":"Odczyt z Hubu jest nieaktualny.","agent_offline":"Agent offline.",
         "agent_online":"Agent online.","agent_heartbeat_stale":"Heartbeat agenta jest nieaktualny.",
         "agent_state_unknown":"Nieznany stan agenta.","agent_revoked":"Agent odwołany.","expected_offline":"Planowo wyłączony.",
         "backup_catalog_not_permitted":"Token tylko do odczytu nie widzi listy archiwów (wymaga VM.Backup i Datastore.AllocateSpace).",
         "backup_catalog_unavailable":"Lista archiwów niedostępna.","backup_archive_missing":"Brak archiwum po terminie.",
         "backup_job_failed":"Zadanie kopii zakończone błędem.","backup_present":"Kopia wykonana w terminie.",
         "backup_disabled":"Plan kopii celowo wyłączony.",
         "automation_completed":"Wykonano w terminie.","automation_failed":"Ostatnie uruchomienie zakończone błędem.",
         "automation_missed":"Brak uruchomienia w oczekiwanym oknie.","automation_disabled":"Zadanie celowo wyłączone.",
         "automation_running":"Zadanie w trakcie.","automation_overdue":"Zadanie trwa dłużej niż okno tolerancji.",
         "automation_completion_pending":"Oczekiwanie na zakończenie w oknie tolerancji.",
         "automation_outcome_unknown":"Wynik z ostrzeżeniami lub nieczytelny.",
         "automation_history_incomplete":"Historia zadań niepełna; nie można rozstrzygnąć.",
         "automation_attribution_ambiguous":"Kilka planów o tych samych parametrach; przypisanie niejednoznaczne.",
         "automation_schedule_unknown":"Uruchomienia spoza planów Proxmox; harmonogram nieznany."}
SEVERITY={"CRITICAL":0,"WARNING":1,"UNKNOWN":2,"STALE":3,"MAINTENANCE":4,"EXPECTED_OFFLINE":5,"OK":6}
CSS="""
:root{color-scheme:dark;--bg:#101418;--panel:#1a2027;--line:#333d48;--text:#e5e9ef;--muted:#aab5c4;--accent:#72a9e6}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px system-ui,sans-serif;line-height:1.5}
header{padding:15px 24px;border-bottom:1px solid var(--line);font-weight:700;letter-spacing:.04em}
.layout{display:grid;grid-template-columns:210px minmax(0,1fr);min-height:calc(100vh - 55px)}nav{padding:18px 12px;border-right:1px solid var(--line)}
nav a{display:block;padding:9px 12px;margin:2px 0;color:var(--muted);text-decoration:none;border-radius:5px}nav a.active{background:#263344;color:#dbeaff;border-left:3px solid var(--accent)}
main{padding:24px;max-width:1450px;width:100%}h1{font-size:25px;margin:0 0 16px}h2{font-size:17px;margin:23px 0 9px}
p{margin:8px 0}.muted{color:var(--muted)}.summary{display:flex;flex-wrap:wrap;gap:12px;margin:14px 0}.tile{border:1px solid var(--line);background:var(--panel);border-radius:7px;padding:12px 16px;flex:1;min-width:125px}
.table{overflow-x:auto;border:1px solid var(--line);border-radius:6px;margin:10px 0}table{border-collapse:collapse;width:100%;text-align:left;min-width:420px}th,td{padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top}th{font-size:12px;color:var(--muted);background:var(--panel);text-transform:uppercase}tr:last-child td{border-bottom:0}
.state{font-weight:650}.OK{color:#76d3a0}.WARNING{color:#ffd084}.CRITICAL{color:#ff9090}.UNKNOWN,.STALE,.MAINTENANCE,.EXPECTED_OFFLINE{color:#aab5c4}
a{color:var(--accent)}select,button{background:#222a33;color:var(--text);border:1px solid var(--line);border-radius:5px;padding:7px;max-width:100%}button{cursor:pointer}form{display:flex;gap:6px;flex-wrap:wrap}footer{color:var(--muted);font-size:12px;margin-top:24px}
@media(max-width:700px){.table{overflow-x:visible}table{min-width:0}thead{display:none}table,tbody,tr,td{display:block}tr{border-bottom:1px solid var(--line);padding:4px 0}tr:last-child{border-bottom:0}td{border:0;padding:3px 12px;display:grid;grid-template-columns:96px minmax(0,1fr);gap:8px;overflow-wrap:anywhere}td::before{content:attr(data-label);color:var(--muted);font-size:12px;text-transform:uppercase;padding-top:2px}header{padding:13px 14px}.layout{display:block}nav{display:flex;overflow-x:auto;padding:6px;border-right:0;border-bottom:1px solid var(--line)}nav a{flex-shrink:0;white-space:nowrap;font-size:13px}main{padding:15px}h1{font-size:21px}.tile{min-width:140px}th,td{padding:8px}}
"""


@dataclass(frozen=True,slots=True)
class PanelSettings:
    username: str
    password_file: Path

    def __post_init__(self):
        validate_id(self.username)
        if not isinstance(self.password_file,Path):
            raise ValueError("invalid panel password file")


def e(value):
    return escape(str(value if value is not None else "—"),quote=True)


def state(value):
    raw=str(value)
    return f'<span class="state {e(raw if raw in State._value2member_map_ else "UNKNOWN")}">{e(LABELS.get(raw,raw))}</span>'


def when(value):
    try:
        if value is None: return "—"
        return datetime.fromtimestamp(value,ZoneInfo("Europe/London")).strftime("%d.%m.%Y %H:%M %Z")
    except (ValueError,OSError,OverflowError,TypeError):
        return "—"


def reason(value):
    return e(REASONS.get(value,"Kod kontroli: "+str(value))) if value else "—"


def table(headers,rows):
    if not rows:
        return '<p class="muted">Brak dostępnych danych. Nie oznacza to sprawności.</p>'
    return '<div class="table"><table><thead><tr>'+''.join(f'<th>{e(h)}</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td data-label="{e(h)}">{cell}</td>' for h,cell in zip(headers,row))+'</tr>' for row in rows)+'</tbody></table></div>'


def severity(value):
    return SEVERITY.get(str(value),SEVERITY["UNKNOWN"])


def by_severity(rows,key):
    """Problems first; stable, so equal states keep their configured order."""
    return sorted(rows,key=lambda r:severity(r[key]))


def oldest(values):
    values=[v for v in values if v is not None]
    return min(values) if values else None


def percent(used,total):
    return f"{100*used/total:.1f}%" if type(used) in (int,float) and type(total) in (int,float) and total>0 else "—"


def get_machines(scheduler,now):
    source=scheduler.settings.proxmox
    if not source: return []
    result=[]
    for row in scheduler.store.inventory(source.source_id):
        fresh=row["source_available"] and row["available"] and 0<=now-row["observed_at"]<source.stale_after
        if not fresh:
            st,why=State.UNKNOWN if not row["source_available"] else State.STALE,"source_unavailable" if not row["source_available"] else "observation_stale"
        elif row["kind"] in ("qemu","lxc"):
            st,why=machine_state(row["actual_state"],row["expected_state"],True)
        else:
            actual=row["actual_state"]
            st,why=(State.OK,"expected_state") if actual in ("online","available") else (State.UNKNOWN,"policy_pending")
        result.append(dict(row,display_state=st,display_reason=why,display_metrics=row["metrics"] if fresh else {}))
    return result


def _backup_snapshot(scheduler,now):
    source=scheduler.settings.proxmox
    return scheduler.store.backups(source.source_id+"/backups",now=now) if source and source.backup_enabled else []


def get_backups(scheduler,now):
    return [r for r in _backup_snapshot(scheduler,now) if not r.get("automation_only")]


def get_automation(scheduler,now):
    """vzdump plans and unplanned runs; source loss and staleness override the stored state."""
    result=[]
    for r in _backup_snapshot(scheduler,now):
        if "automation_state" not in r:continue
        if not r["source_available"]:
            st,why=State.UNKNOWN,"backup_source_unavailable"
        elif r["state"]==State.STALE.value:
            st,why=State.STALE,"backup_observation_stale"
        else:
            st,why=State(r["automation_state"]),r["automation_reason"]
        result.append(dict(r,display_state=st,display_reason=why))
    return result


def get_agents(scheduler,now):
    cfg=scheduler.settings.sentinel
    if not cfg: return []
    result=[]
    for row in scheduler.store.agents(cfg.source_id):
        st,why=assess_agent(row,cfg,now,source_available=row["source_available"],observed_at=row["observed_at"])
        result.append(dict(row,display_state=st,display_reason=why))
    return result


def get_services(scheduler,now):
    return [scheduler.store.current(s.check_id,now=now) for s in scheduler.settings.services]


def get_events(scheduler):
    with scheduler.store.connection() as db:
        return [dict(r) for r in db.execute("""SELECT i.*,o.state AS delivery_state FROM incidents i
                LEFT JOIN notification_outbox o ON o.incident_id=i.id AND o.event='OPEN'
                ORDER BY (i.closed_at IS NOT NULL),i.last_seen_at DESC LIMIT 200""")]


def summary_state(values):
    if not values:return State.UNKNOWN
    for candidate in (State.CRITICAL,State.WARNING,State.UNKNOWN,State.STALE):
        if candidate in values:return candidate
    return State.OK if State.OK in values else State.UNKNOWN


def page(scheduler,section,csrf,channels):
    now=utc_now()
    machines=by_severity(get_machines(scheduler,now),"display_state")
    backups=by_severity(get_backups(scheduler,now),"state")
    services=by_severity(get_services(scheduler,now),"state")
    agents=by_severity(get_agents(scheduler,now),"display_state")
    automation=by_severity(get_automation(scheduler,now),"display_state")
    events=get_events(scheduler)
    active=[r for r in events if r["closed_at"] is None]
    title=dict(SECTIONS)[section]
    if section=="dashboard":
        objects={"machines":[(r["name"],r["display_state"],r["display_reason"],r["observed_at"]) for r in machines],
                 "backups":[(f'{r["plan_id"]} / {r["vmid"]}',r["state"],r.get("reason"),r["observed_at"]) for r in backups],
                 "services":[(r["check_id"],r["state"],r["reason"],r["observed_at"]) for r in services],
                 "sentinel":[(r["hostname"],r["display_state"],r["display_reason"],r["observed_at"]) for r in agents],
                 "automation":[(f'vzdump {r["plan_id"]} / {r["vmid"]}',r["display_state"],r["display_reason"],r["observed_at"]) for r in automation]}
        groups=[(key,[o[1] for o in rows],oldest(o[3] for o in rows)) for key,rows in objects.items()]
        overall=summary_state([summary_state(v) for _,v,_ in groups]+[r["state"] for r in active if not r["suppressed_by"]])
        problems=sorted(((key,)+o for key,rows in objects.items() for o in rows if str(o[1]) not in ("OK","EXPECTED_OFFLINE")),key=lambda o:severity(o[2]))
        content=f'<p>Stan ogólny: {state(overall)} · BMS: {state(State.OK if scheduler.healthy() else State.UNKNOWN)}</p><p class="muted">Czas widoku: {e(when(now))}. Kontrole z perspektywy BMS, nie internetu.</p>'
        content+='<h2>Wymagają uwagi</h2>'+(table(("Obiekt","Sekcja","Stan","Powód","Odczyt"),[(e(name),f'<a href="/{key}">{e(dict(SECTIONS)[key])}</a>',state(st),reason(why),e(when(seen))) for key,name,st,why,seen in problems]) if problems else '<p class="muted">Brak obiektów z problemem lub brakiem danych w skonfigurowanych źródłach.</p>')
        content+='<div class="summary">'+''.join(f'<div class="tile"><a href="/{key}">{e(dict(SECTIONS)[key])}</a><p>{state(summary_state(values))}</p><span class="muted">{len(values)} obiektów · Najstarszy odczyt: {e(when(seen))}</span></div>' for key,values,seen in sorted(groups,key=lambda g:severity(summary_state(g[1]))))+'</div>'
        content+='<h2>Aktywne incydenty</h2>'+table(("Kontrola","Stan","Problem","Od","Wpływ"),[(e(r["check_id"]),state(r["state"]),reason(r["reason"]),e(when(r["opened_at"])),e(r["suppressed_by"] or "—")) for r in active])
    elif section=="machines":
        rows=[]
        for r in machines:
            metrics=r["display_metrics"]
            controls="—"
            if r["kind"] in ("qemu","lxc"):
                options=''.join(f'<option value="{key}"'+(' selected' if key==r["expected_state"] else '')+f'>{e(LABELS[key])}</option>' for key in ("pending","running","stopped","any"))
                controls=f'<form method="post" action="/machine-policy"><input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="object_id" value="{e(r["object_id"])}"><select name="expected_state" aria-label="Oczekiwany stan">{options}</select><button>Zapisz</button></form>'
            rows.append((e(r["name"]),e(r["kind"]),state(r["display_state"]),reason(r["display_reason"]),
                         e(f'{metrics["cpu_percent"]:.1f}%' if metrics.get("cpu_percent") is not None else "—"),
                         e(percent(metrics.get("memory_used_bytes"),metrics.get("memory_capacity_bytes"))),
                         e(percent(metrics.get("filesystem_used_bytes"),metrics.get("filesystem_capacity_bytes"))),
                         e(when(r["observed_at"])),controls))
        content='<p class="muted">Dla VM zajętość dotyczy głównego systemu plików (/), gdy dostępny jest odczyt z agenta gościa. Brak danych nie oznacza 0%.</p>'+table(("Maszyna","Typ","Stan","Powód","CPU","RAM","Dysk / storage","Odczyt","Polityka"),rows)
    elif section=="backups":
        content='<p class="muted">Obecność archiwum nie potwierdza możliwości odtworzenia.</p>'+table(("Plan / VMID","Stan","Zadanie","Archiwum","Integralność","Odtworzenie","Odczyt"),
            [(e(f'{r["plan_id"]} / {r["vmid"]}'),state(r["state"]),e(LABELS.get(r.get("job_outcome"),r.get("job_outcome"))),
              e(LABELS.get(r.get("archive"),r.get("archive"))),e(LABELS.get(r.get("integrity"),r.get("integrity"))),
              e(LABELS.get(r.get("restore"),r.get("restore"))),e(when(r["observed_at"]))) for r in backups])
    elif section=="services":
        content=table(("Kontrola","Stan","Powód","Odczyt"),[(e(r["check_id"]),state(r["state"]),reason(r["reason"]),e(when(r["observed_at"]))) for r in services])
    elif section=="sentinel":
        content=table(("Agent","Stan","Wersja","Ostatni heartbeat","Odczyt"),[(e(r["hostname"]),state(r["display_state"]),e(r["agent_version"] if r["source_available"] and r["display_state"]!=State.STALE else None),e(when(r["last_seen_at"])),e(when(r["observed_at"]))) for r in agents])
    elif section=="automation":
        content='<p class="muted">Źródło: historia zadań vzdump w Proxmox (tylko odczyt). Zadanie liczy się do planu tylko, gdy jego log wskazuje te same maszyny, storage i węzeł w oknie harmonogramu. Inne automatyzacje (cron, timery systemd) nie mają zweryfikowanego źródła.</p>'+table(("Zadanie","Stan","Powód","Harmonogram","Termin","Ostatni przebieg","Wynik","Odczyt"),
            [(e(f'vzdump {r["plan_id"]} / {r["vmid"]}' if not r.get("automation_only") else f'vzdump poza planami ({r.get("runs_seen")} w historii)'),
              state(r["display_state"]),reason(r["display_reason"]),e(r.get("schedule")),e(when(r.get("due_at"))),
              e(when(r.get("last_run_at"))),e(r.get("last_run_status")),e(when(r["observed_at"]))) for r in automation])
    elif section=="events":
        content=table(("ID","Kontrola","Stan","Powód","Od","Zamknięcie","Powiadomienie"),[(e(f'BMS-{r["id"]:06d}'),e(r["check_id"]),state(r["state"]),reason(r["reason"]),e(when(r["opened_at"])),e(when(r["closed_at"])),e(r["delivery_state"])) for r in events])
    else:
        content='<p>Konfiguracja źródeł i sekretów jest przechowywana lokalnie. Politykę oczekiwanego stanu maszyny można zmienić w zakładce Maszyny.</p>'
        channel_labels={"idle":"Brak oczekujących powiadomień","SENT":"Wysłano","RETRY":"Ponowienie","FAILED":"Błąd","UNCERTAIN":"Dostarczenie niepewne","credentials_unavailable":"Brak danych dostępu","sent":"Wysłano sygnał","failed":"Błąd wysyłki","scheduler_not_ready":"Scheduler niegotowy","worker_error":"Błąd kanału"}
        content+=table(("Element","Stan"),[(e("Telegram"),e(channel_labels.get(channels.get("telegram"),"Nie skonfigurowano" if scheduler.settings.telegram is None else "Oczekuje"))),(e("Watchdog"),e(channel_labels.get(channels.get("watchdog"),"Nie skonfigurowano" if scheduler.settings.watchdog is None else "Oczekuje")))])
    nav=''.join(f'<a href="/{key}"'+(' class="active" aria-current="page"' if key==section else '')+f'>{e(label)}</a>' for key,label in SECTIONS)
    return f'<!doctype html><html lang="pl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)} · BMS</title><style>{CSS}</style></head><body><header>BLACKSERV MONITORING</header><div class="layout"><nav aria-label="Nawigacja">{nav}</nav><main><h1>{e(title)}</h1>{content}<footer>Tryb monitorowania: odczyt i powiadomienia. Bez automatycznych napraw.</footer></main></div></body></html>'


HEADERS={"Cache-Control":"no-store","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer"}


def authorized(request,cfg):
    from .runtime import read_secret
    if request.url.scheme!="https":
        try:
            if not ipaddress.ip_address(request.client.host).is_loopback:return False
        except (ValueError,AttributeError): return False
    raw=request.headers.get("authorization","")
    if not raw.startswith("Basic ") or len(raw)>4096:return False
    try:
        pair=base64.b64decode(raw[6:],validate=True).split(b":",1)
        password=read_secret(cfg.password_file).encode()
        if len(pair)!=2 or len(password)<16:return False
        user_ok=hmac.compare_digest(pair[0],cfg.username.encode())
        password_ok=hmac.compare_digest(pair[1],password)
        return user_ok and password_ok
    except (ValueError,OSError,binascii.Error):
        return False


def install_panel(app,scheduler):
    cfg=scheduler.settings.panel
    if cfg is None:return
    csrf=secrets.token_urlsafe(32)
    def denied():
        return PlainTextResponse("Wymagane uwierzytelnienie.",status_code=401,headers=dict(HEADERS,**{"WWW-Authenticate":'Basic realm="BMS"'}))
    @app.get("/")
    @app.get("/{section}")
    async def view(request: Request,section="dashboard"):
        if section not in dict(SECTIONS):return PlainTextResponse("Nie znaleziono.",status_code=404,headers=HEADERS)
        if not authorized(request,cfg):return denied()
        return HTMLResponse(page(scheduler,section,csrf,getattr(app.state,"channels",{})),headers=HEADERS)
    @app.post("/machine-policy")
    async def change_policy(request: Request):
        if not authorized(request,cfg):return denied()
        origin=request.headers.get("origin")
        if origin is not None and origin!=str(request.base_url).rstrip("/"):
            return PlainTextResponse("Odmowa.",status_code=403,headers=HEADERS)
        if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
            return PlainTextResponse("Nieprawidłowe dane.",status_code=400,headers=HEADERS)
        buf=bytearray()
        async for chunk in request.stream():
            if len(buf)+len(chunk)>4096:return PlainTextResponse("Nieprawidłowe dane.",status_code=400,headers=HEADERS)
            buf.extend(chunk)
        try:
            form=parse_qs(buf.decode(),strict_parsing=True,max_num_fields=3)
            if set(form)!={"csrf","object_id","expected_state"} or any(len(v)!=1 for v in form.values()):
                raise ValueError("invalid form")
            if not hmac.compare_digest(form["csrf"][0].encode(),csrf.encode()):
                return PlainTextResponse("Odmowa.",status_code=403,headers=HEADERS)
            key=form["object_id"][0]
            if not any(r["object_id"]==key and r["kind"] in ("qemu","lxc") for r in get_machines(scheduler,utc_now())):
                raise ValueError("invalid machine")
            scheduler.store.set_expected_state(key,form["expected_state"][0])
        except (ValueError,KeyError):
            return PlainTextResponse("Nieprawidłowe dane.",status_code=400,headers=HEADERS)
        return RedirectResponse("/machines",status_code=303,headers=HEADERS)
