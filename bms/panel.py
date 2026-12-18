"""Authenticated, server-rendered Polish operator panel. No arbitrary target execution.

Mobile-first: every object is one line (status symbol, name, type, short reason, age) that expands
to its details. No JavaScript: navigation and expansion use <details>. Missing data is always shown
as missing ("Brak danych"), never as OK or 0%.
"""
import base64
import binascii
from dataclasses import dataclass
from datetime import datetime, timezone
import hmac
from html import escape
import ipaddress
from pathlib import Path
import secrets
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, PlainTextResponse
from .models import State, utc_now, validate_id
from .inventory import machine_state
from .adapters.sentinel import assess_agent

SECTIONS=(("dashboard","Pulpit"),("machines","Maszyny"),("backups","Kopie zapasowe"),
          ("services","Usługi"),("sentinel","Sentinel"),("automation","Automatyzacje"),
          ("events","Zdarzenia"),("settings","Ustawienia"))
SOURCES=("machines","backups","services","sentinel","automation")
LABELS={"OK":"Sprawny","WARNING":"Ostrzeżenie","CRITICAL":"Krytyczny","UNKNOWN":"Brak danych",
        "STALE":"Dane nieaktualne","MAINTENANCE":"Konserwacja","EXPECTED_OFFLINE":"Planowo wyłączony",
        "NOT_VERIFIED":"Niezweryfikowane","PRESENT":"Obecna","MISSING":"Brak","FAILED":"Niepowodzenie",
        "RUNNING":"W trakcie","online":"Online","offline":"Offline","running":"Uruchomiona",
        "stopped":"Zatrzymana","pending":"Oczekuje na politykę","any":"Dowolny stan"}
# Symbol per state: colour is never the only signal.
SYMBOLS={"OK":"✓","WARNING":"!","CRITICAL":"✕","UNKNOWN":"?","STALE":"≈","MAINTENANCE":"M","EXPECTED_OFFLINE":"–"}
KINDS={"qemu":"VM","lxc":"LXC","node":"Węzeł","storage":"Storage","http":"HTTP","tcp":"TCP","tls":"TLS","dns":"DNS"}
REASONS={"no_observation":"Nie wykonano jeszcze kontroli.","observation_stale":"Ostatni odczyt jest nieaktualny.",
         "policy_pending":"Nie określono oczekiwanego stanu.","source_unavailable":"Źródło danych niedostępne.",
         "source_credentials_unavailable":"Nie skonfigurowano dostępu do źródła.",
         "machine_state_unknown":"Nieznany stan maszyny.",
         "http_content_mismatch":"Nieprawidłowa treść odpowiedzi HTTP.","http_status_mismatch":"Nieoczekiwany kod HTTP.",
         "backup_task_attribution_unknown":"Nie można przypisać zadania do harmonogramu.",
         "backup_source_unavailable":"Źródło kopii niedostępne.","sentinel_source_unavailable":"Brak odczytu z Hubu.",
         "unexpected_machine_state":"Stan niezgodny z oczekiwaniem.","expected_state":"Stan zgodny z oczekiwaniem.",
         "http_contract_met":"Odpowiedź HTTP zgodna z oczekiwaniem.","tcp_connected":"Połączenie TCP nawiązane.",
         "tls_verified":"Certyfikat TLS zweryfikowany.","dns_resolved":"Nazwa DNS rozwiązana zgodnie z oczekiwaniem.",
         "service_unreachable":"Usługa nieosiągalna.","service_timeout":"Przekroczono czas odpowiedzi.",
         "probe_timeout":"Przekroczono czas kontroli (brak odpowiedzi).","probe_error":"Błąd wykonania kontroli.",
         "tls_verification_failed":"Weryfikacja TLS nie powiodła się.","tls_expiry_unknown":"Nieznana data wygaśnięcia certyfikatu.",
         "tls_expiring":"Certyfikat TLS wkrótce wygasa.",
         "dns_no_addresses":"Nazwa DNS nie zwraca adresów.","dns_address_mismatch":"DNS zwraca nieoczekiwane adresy.",
         "service_ca_unavailable":"Brak pliku CA dla kontroli.","http_response_too_large":"Odpowiedź HTTP zbyt duża do oceny.",
         "service_contract_error":"Błąd wykonania kontroli.","backup_observation_stale":"Odczyt kopii jest nieaktualny.",
         "sentinel_snapshot_stale":"Odczyt z Hubu jest nieaktualny.","agent_offline":"Agent offline.",
         "agent_online":"Agent online.","agent_heartbeat_stale":"Heartbeat agenta jest nieaktualny.",
         "agent_state_unknown":"Nieznany stan agenta.","agent_revoked":"Agent odwołany.","expected_offline":"Planowo wyłączony.",
         "sentinel_inventory_unavailable":"Lista agentów niedostępna.",
         "source_contract_error":"Nieprawidłowa odpowiedź źródła.","source_http_error":"Źródło zwróciło błąd HTTP.",
         "source_read_failed":"Odczyt ze źródła nie powiódł się.","source_response_too_large":"Odpowiedź źródła zbyt duża.",
         "backup_catalog_not_permitted":"Token tylko do odczytu nie widzi listy archiwów (wymaga VM.Backup i Datastore.AllocateSpace).",
         "backup_catalog_unavailable":"Lista archiwów niedostępna.","backup_archive_missing":"Brak archiwum po terminie.",
         "backup_archive_outdated":"Najnowsze archiwum jest starsze niż termin.","backup_due_pending":"Termin kopii jeszcze trwa.",
         "backup_evidence_incomplete":"Niepełne dowody wykonania kopii.","backup_missed":"Kopia nie wykonana w terminie.",
         "backup_overdue":"Kopia po terminie.","backup_running":"Kopia w trakcie.",
         "backup_schedule_unknown":"Nieznany harmonogram kopii.","backup_selector_unknown":"Nieznany wybór maszyn w planie kopii.",
         "backup_timestamp_invalid":"Nieprawidłowy czas archiwum.","backup_verification_failed":"Weryfikacja kopii nie powiodła się.",
         "backup_job_failed":"Zadanie kopii zakończone błędem.","backup_present":"Kopia wykonana w terminie.",
         "backup_disabled":"Plan kopii celowo wyłączony.",
         "backup_job_completed":"Zadanie kopii zakończone w terminie (archiwum niezweryfikowane).",
         "automation_completed":"Wykonano w terminie.","automation_failed":"Ostatnie uruchomienie zakończone błędem.",
         "automation_missed":"Brak uruchomienia w oczekiwanym oknie.","automation_disabled":"Zadanie celowo wyłączone.",
         "automation_running":"Zadanie w trakcie.","automation_overdue":"Zadanie trwa dłużej niż okno tolerancji.",
         "automation_completion_pending":"Oczekiwanie na zakończenie w oknie tolerancji.",
         "automation_outcome_unknown":"Wynik z ostrzeżeniami lub nieczytelny.",
         "automation_history_incomplete":"Historia zadań niepełna; nie można rozstrzygnąć.",
         "automation_attribution_ambiguous":"Kilka planów o tych samych parametrach; przypisanie niejednoznaczne.",
         "automation_schedule_unknown":"Uruchomienia spoza planów Proxmox; harmonogram nieznany.",
         "automation_evidence_invalid":"Nieprawidłowe dane historii zadań.","automation_source_stale":"Odczyt historii zadań jest nieaktualny."}
# One-line versions for list rows; the full sentence stays in the expanded details.
SHORT={"backup_catalog_not_permitted":"Brak wglądu w listę archiwów (uprawnienia tokenu)",
       "policy_pending":"Czeka na politykę stanu","automation_schedule_unknown":"Uruchomienia poza planami",
       "probe_timeout":"Brak odpowiedzi w czasie kontroli","no_observation":"Jeszcze nie sprawdzono",
       "observation_stale":"Odczyt nieaktualny","expected_state":"Stan zgodny","expected_offline":"Planowo wyłączony",
       "http_contract_met":"HTTP zgodny","tcp_connected":"TCP połączone","tls_verified":"TLS zweryfikowany",
       "dns_resolved":"DNS zgodny","backup_present":"Kopia w terminie","automation_completed":"Wykonano w terminie",
       "automation_disabled":"Celowo wyłączone","backup_disabled":"Plan celowo wyłączony",
       "backup_job_completed":"Zadanie w terminie","automation_missed":"Brak uruchomienia w oknie"}
SOURCE_GAPS={"machines":"Dodaj [proxmox] z tokenem tylko do odczytu (PVEAuditor).",
             "backups":"Włącz backup_enabled w [proxmox] (odczyt planów i historii zadań vzdump).",
             "services":"Dodaj kontrole [[services]] w konfiguracji.",
             "sentinel":"Token Hubu tylko do odczytu dla BMS i sekcja [sentinel].",
             "automation":"Włącz backup_enabled w [proxmox] (historia zadań vzdump)."}
# List order: problems first, then OK, then intended non-running states last.
SEVERITY={"CRITICAL":0,"WARNING":1,"UNKNOWN":2,"STALE":3,"OK":4,"MAINTENANCE":5,"EXPECTED_OFFLINE":6}
# Tile buckets. EXPECTED_OFFLINE and MAINTENANCE are intended states and count as OK;
# STALE counts with UNKNOWN (data cannot be trusted).
BUCKETS=(("OK","OK",("OK","EXPECTED_OFFLINE","MAINTENANCE")),("WARNING","Ostrz.",("WARNING",)),
         ("CRITICAL","Kryt.",("CRITICAL",)),("UNKNOWN","Brak",("UNKNOWN","STALE")))
QUIET=("OK","EXPECTED_OFFLINE")
CSS="""
:root{color-scheme:dark;--bg:#0f1317;--panel:#171d24;--panel2:#1d252e;--line:#2c3643;--text:#e6eaf0;--muted:#9eabbb;
--accent:#7fb2ea;--ok:#6fcf97;--warn:#f2c46d;--crit:#ff8a8a;--unk:#b4bfcc}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
a{color:var(--accent)}
.top{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:10px;padding:8px 12px;background:var(--bg);border-bottom:1px solid var(--line)}
.brand{font-weight:750;letter-spacing:.06em;color:var(--text);text-decoration:none;white-space:nowrap}
.menu{margin-left:auto;position:relative}
.menu>summary{list-style:none;cursor:pointer;padding:7px 12px;border:1px solid var(--line);border-radius:8px;background:var(--panel);white-space:nowrap}
.menu>summary::-webkit-details-marker{display:none}.menu>summary::before{content:"☰ "}
.menu[open]>summary{background:var(--panel2)}
.menu nav{position:absolute;right:0;top:calc(100% + 6px);min-width:230px;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:6px;box-shadow:0 10px 30px #000a}
nav a{display:flex;justify-content:space-between;gap:12px;padding:10px 12px;color:var(--text);text-decoration:none;border-radius:7px}
nav a[aria-current]{background:#243245;color:#dbeaff;font-weight:650}
nav .n{font-size:12px;color:var(--bg);background:var(--unk);border-radius:9px;padding:0 7px;align-self:center}
nav .n.CRITICAL{background:var(--crit)}nav .n.WARNING{background:var(--warn)}
.side{display:none}
main{padding:12px;max-width:1200px;width:100%}
h1{font-size:20px;margin:4px 0 10px}h2{font-size:15px;margin:20px 0 8px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
p{margin:6px 0}.muted{color:var(--muted)}.small{font-size:13px}
.b{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:50%;font-size:13px;font-weight:800;flex:none;color:#0f1317}
.b.OK{background:var(--ok)}.b.WARNING{background:var(--warn)}.b.CRITICAL{background:var(--crit)}
.b.UNKNOWN,.b.STALE{background:transparent;color:var(--unk);border:2px dashed var(--unk)}
.b.EXPECTED_OFFLINE,.b.MAINTENANCE{background:transparent;color:var(--muted);border:2px solid var(--muted)}
.b.GAP{background:transparent;color:var(--warn);border:2px dotted var(--warn);font-weight:600}
.info .name{color:var(--muted)}.gap .sub{white-space:normal}
.state{font-weight:650}.state.OK{color:var(--ok)}.state.WARNING{color:var(--warn)}.state.CRITICAL{color:var(--crit)}
.state.UNKNOWN,.state.STALE,.state.MAINTENANCE,.state.EXPECTED_OFFLINE{color:var(--unk)}
.status{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--panel)}
.status .why{flex-basis:100%;font-size:13px;color:var(--muted)}
.tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:10px 0}
.tile{display:block;padding:10px;border:1px solid var(--line);border-radius:10px;background:var(--panel);color:var(--text);text-decoration:none;min-width:0}
.tile .h{display:flex;align-items:center;gap:8px;font-weight:650;line-height:1.2}.tile .h span:last-child{overflow-wrap:anywhere}
.counts{display:flex;flex-wrap:wrap;gap:2px 10px;margin-top:6px;font-size:13px;color:var(--muted)}
.counts b{color:var(--text)}.counts .WARNING b{color:var(--warn)}.counts .CRITICAL b{color:var(--crit)}
.tile .when{display:block;font-size:12px;color:var(--muted);margin-top:4px}.tile .when .age{text-align:left}
.list{border:1px solid var(--line);border-radius:10px;background:var(--panel);overflow:hidden}
.row,.list>.line{border-top:1px solid var(--line)}.list>:first-child{border-top:0}
a.line{color:var(--text);text-decoration:none}
.row>summary,.line{display:grid;grid-template-columns:22px minmax(0,1fr) auto;column-gap:10px;row-gap:4px;align-items:center;padding:9px 12px;list-style:none}
.row>summary{cursor:pointer}.row>summary::-webkit-details-marker{display:none}
.row[open]>summary{background:var(--panel2)}
.name{display:block;font-weight:600;overflow-wrap:anywhere;line-height:1.3}
.sub{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px;color:var(--muted)}
.age{font-size:12px;color:var(--muted);white-space:nowrap;text-align:right}
.row>summary>.age,.line>.age{grid-row:1;grid-column:3}
.metrics{grid-column:2/4;grid-row:2;display:flex;gap:10px;font-size:12px;color:var(--muted)}.metrics:empty{display:none}
.m{display:flex;align-items:center;gap:4px;min-width:0;flex:1}.m.none{opacity:.75}
.bar{flex:1;max-width:60px;height:6px;border-radius:3px;background:#2a3440;overflow:hidden}.bar i{display:block;height:100%;background:var(--accent)}
.more{padding:4px 12px 12px 44px;font-size:14px}
dl{display:grid;grid-template-columns:minmax(90px,max-content) minmax(0,1fr);gap:4px 12px;margin:6px 0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}
.group .names{margin:4px 0 0;padding-left:18px}
.closed .name{color:var(--muted)}
select,button{font:inherit;background:#222a33;color:var(--text);border:1px solid var(--line);border-radius:7px;padding:8px 10px;max-width:100%}
button{cursor:pointer}form{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.empty{padding:12px;color:var(--muted)}
footer{color:var(--muted);font-size:12px;margin:24px 0 12px}
@media(min-width:760px){
 .menu{display:none}.layout{display:grid;grid-template-columns:220px minmax(0,1fr)}
 .side{display:block;padding:12px 10px;border-right:1px solid var(--line);min-height:calc(100vh - 45px)}
 main{padding:18px 24px}h1{font-size:23px}
 .tiles{grid-template-columns:repeat(5,minmax(0,1fr))}
 .row>summary,.line{grid-template-columns:22px minmax(0,1fr) minmax(0,300px) 96px}
 .metrics{grid-column:3;grid-row:1}.metrics:empty{display:block}.row>summary>.age,.line>.age{grid-column:4}
}
"""


@dataclass(frozen=True,slots=True)
class PanelSettings:
    username: str
    password_file: Path
    # Public origin behind a reverse proxy (e.g. https://panel.example). Accepted as a form Origin
    # in addition to the origin of the request itself; the CSRF token is still required.
    public_origin: str | None = None

    def __post_init__(self):
        validate_id(self.username)
        if not isinstance(self.password_file,Path):
            raise ValueError("invalid panel password file")
        if self.public_origin is not None:
            p=urlsplit(self.public_origin) if isinstance(self.public_origin,str) else None
            if (p is None or p.scheme!="https" or not p.hostname or p.username or p.password
                    or p.path or p.query or p.fragment or self.public_origin!=f"https://{p.netloc}"):
                raise ValueError("invalid panel public origin")


# ---------------------------------------------------------------- formatting helpers

def e(value):
    return escape(str(value if value is not None else "—"),quote=True)


def norm(value):
    raw=str(value)
    return raw if raw in State._value2member_map_ else "UNKNOWN"


def state(value):
    raw=str(value)
    return f'<span class="state {norm(raw)}">{e(LABELS.get(raw,raw))}</span>'


def badge(value):
    raw=norm(value)
    return f'<span class="b {raw}" role="img" aria-label="{e(LABELS[raw])}" title="{e(LABELS[raw])}">{SYMBOLS[raw]}</span>'


def when(value):
    try:
        if value is None: return "—"
        return datetime.fromtimestamp(value,ZoneInfo("Europe/London")).strftime("%d.%m.%Y %H:%M %Z")
    except (ValueError,OSError,OverflowError,TypeError):
        return "—"


def ago(value,now):
    """Relative age for list rows; the absolute time is in the title and in the details."""
    if type(value) not in (int,float):
        return '<span class="age">brak odczytu</span>'
    delta=now-value
    if delta<-60:
        text=when(value)
    elif delta<60:
        text="<1 min temu"
    elif delta<3600:
        text=f"{int(delta//60)} min temu"
    elif delta<86400:
        text=f"{int(delta//3600)} godz. temu"
    else:
        text=f"{int(delta//86400)} d temu"
    try:
        iso=datetime.fromtimestamp(value,timezone.utc).isoformat(timespec="seconds")
    except (ValueError,OSError,OverflowError):
        return f'<span class="age">{e(text)}</span>'
    return f'<time class="age" datetime="{iso}" title="{e(when(value))}">{e(text)}</time>'


def reason(value):
    return e(REASONS.get(value,"Kod kontroli: "+str(value))) if value else "—"


def short_reason(value):
    if not value:return "—"
    return e(SHORT.get(value) or REASONS.get(value,"Kod kontroli: "+str(value)).rstrip("."))


def plural(n,one,few,many):
    if n==1:return one
    return few if n%10 in (2,3,4) and n%100 not in (12,13,14) else many


def severity(value):
    return SEVERITY.get(str(value),SEVERITY["UNKNOWN"])


def by_severity(rows,key):
    """Problems first; stable, so equal states keep their configured order."""
    return sorted(rows,key=lambda r:severity(r[key]))


def oldest(values):
    values=[v for v in values if v is not None]
    return min(values) if values else None


def ratio(used,total):
    return 100*used/total if type(used) in (int,float) and type(total) in (int,float) and total>0 else None


def percent(used,total):
    value=ratio(used,total)
    return f"{value:.1f}%" if value is not None else "—"


def size(value):
    if type(value) not in (int,float):return "—"
    for unit in ("B","KiB","MiB","GiB","TiB"):
        if abs(value)<1024 or unit=="TiB":
            return f"{value:.0f} {unit}" if unit=="B" else f"{value:.1f} {unit}"
        value/=1024


def duration(seconds):
    if type(seconds) not in (int,float) or seconds<0:return "—"
    days,rest=divmod(int(seconds),86400)
    return f"{days} d {rest//3600} godz." if days else f"{rest//3600} godz. {rest%3600//60} min"


def meter(label,value):
    """Small bar plus number. Missing data shows a dash and no bar, never an empty (0%) bar."""
    if value is None:
        return f'<span class="m none" title="{e(label)}: brak danych">{e(label)} —</span>'
    value=max(0.0,min(100.0,value))
    return (f'<span class="m" title="{e(label)} {value:.1f}%">{e(label)}'
            f'<span class="bar"><i style="width:{value:.0f}%"></i></span>{value:.0f}%</span>')


# ---------------------------------------------------------------- data

def get_machines(scheduler,now):
    source=scheduler.settings.proxmox
    if not source: return []
    result=[]
    for row in scheduler.store.inventory(source.source_id):
        configured=source.configured_policy(row["kind"],row["object_id"])
        expected=configured or row["expected_state"]
        fresh=row["source_available"] and row["available"] and 0<=now-row["observed_at"]<source.stale_after
        if not fresh:
            st,why=State.UNKNOWN if not row["source_available"] else State.STALE,"source_unavailable" if not row["source_available"] else "observation_stale"
        elif row["kind"] in ("qemu","lxc"):
            st,why=machine_state(row["actual_state"],expected,True)
        else:
            actual=row["actual_state"]
            st,why=(State.OK,"expected_state") if actual in ("online","available") else (State.UNKNOWN,"policy_pending")
        result.append(dict(row,expected_state=expected,policy_source="config" if configured else "panel",
                           display_state=st,display_reason=why,display_metrics=row["metrics"] if fresh else {}))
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


def configured_sources(settings):
    proxmox=settings.proxmox
    backups=bool(proxmox and proxmox.backup_enabled)
    return {"machines":proxmox is not None,"backups":backups,"services":bool(settings.services),
            "sentinel":settings.sentinel is not None,"automation":backups}


# ---------------------------------------------------------------- view model
# Each object becomes an Item: one list row on its tab and, when not OK, one entry on the dashboard.

@dataclass(slots=True)
class Item:
    section: str
    key: str
    name: str
    kind: str
    state: str
    reason: str | None
    observed_at: float | None
    details: list
    metrics: list | None = None
    form: str = ""
    css: str = ""
    informational: bool = False  # shown in its list, but never part of counts or the overall state


def machine_items(machines,csrf):
    items=[]
    for r in machines:
        m=r["display_metrics"]
        cpu=m.get("cpu_percent") if type(m.get("cpu_percent")) in (int,float) else None
        ram=ratio(m.get("memory_used_bytes"),m.get("memory_capacity_bytes"))
        disk=ratio(m.get("filesystem_used_bytes"),m.get("filesystem_capacity_bytes"))
        guest=r["kind"] in ("qemu","lxc")
        details=[("Stan",state(r["display_state"])),("Powód",reason(r["display_reason"])),
                 ("Identyfikator",e(r["object_id"])),("Stan rzeczywisty",e(LABELS.get(r["actual_state"],r["actual_state"])))]
        if guest:
            source="konfiguracja" if r["policy_source"]=="config" else "panel"
            details.append(("Oczekiwany stan",f'{e(LABELS[r["expected_state"]])} <span class="muted">({source})</span>'))
        details+=[("CPU",e(f"{cpu:.1f}%" if cpu is not None else "—")),
                  ("RAM",e(f'{percent(m.get("memory_used_bytes"),m.get("memory_capacity_bytes"))} · {size(m.get("memory_used_bytes"))} z {size(m.get("memory_capacity_bytes"))}')),
                  ("Dysk" if guest or r["kind"]=="node" else "Storage",
                   e(f'{percent(m.get("filesystem_used_bytes"),m.get("filesystem_capacity_bytes"))} · {size(m.get("filesystem_used_bytes"))} z {size(m.get("filesystem_capacity_bytes"))}')),
                  ("Czas działania",e(duration(m.get("uptime_seconds")))),("Odczyt",e(when(r["observed_at"])))]
        form=""
        if guest and r["policy_source"]=="config":
            form='<p class="muted small">Polityka ustawiona w konfiguracji BMS; zmiana tylko w pliku konfiguracji.</p>'
        elif guest:
            options=''.join(f'<option value="{key}"'+(' selected' if key==r["expected_state"] else '')+f'>{e(LABELS[key])}</option>' for key in ("pending","running","stopped","any"))
            form=(f'<form method="post" action="/machine-policy"><input type="hidden" name="csrf" value="{e(csrf)}">'
                  f'<input type="hidden" name="object_id" value="{e(r["object_id"])}">'
                  f'<select name="expected_state" aria-label="Oczekiwany stan">{options}</select><button>Zapisz politykę</button></form>')
        metrics=[meter("CPU",cpu),meter("RAM",ram),meter("Dysk",disk)] if r["kind"]!="storage" else [meter("Zajęte",disk)]
        items.append(Item("machines",r["object_id"],r["name"],KINDS.get(r["kind"],r["kind"]),str(r["display_state"]),
                          r["display_reason"],r["observed_at"],details,metrics,form))
    return items


def backup_items(backups,guest_names):
    items=[]
    for r in backups:
        vmid=r.get("vmid")
        guest=guest_names.get(str(vmid))
        details=[("Stan",state(r["state"])),("Powód",reason(r.get("reason"))),
                 ("Maszyna",e(f'{guest} ({vmid})' if guest else vmid)),
                 ("Zadanie",e(LABELS.get(r.get("job_outcome"),r.get("job_outcome")))),
                 ("Archiwum",e(LABELS.get(r.get("archive"),r.get("archive")))
                  +(' <span class="muted">(lista archiwów wymaga uprawnień poziomu zapisu; token BMS pozostaje tylko do odczytu)</span>'
                    if r.get("archive_reason")=="backup_catalog_not_permitted" else "")),
                 ("Integralność",e(LABELS.get(r.get("integrity"),r.get("integrity")))),
                 ("Odtworzenie",e(LABELS.get(r.get("restore"),r.get("restore")))),("Odczyt",e(when(r["observed_at"])))]
        items.append(Item("backups",f'{r["plan_id"]}/{vmid}',f'{r["plan_id"]} / {vmid}',
                          f'{guest} ({vmid})' if guest else f"VMID {vmid}",str(r["state"]),r.get("reason"),r["observed_at"],details))
    return items


def service_items(services,specs):
    items=[]
    for r in services:
        spec=specs.get(r["check_id"])
        target=(spec.url or (f"{spec.host}:{spec.port}" if spec.port else spec.host)) if spec else None
        details=[("Stan",state(r["state"])),("Powód",reason(r["reason"])),("Obiekt",e(r.get("object_id"))),
                 ("Rodzaj",e(KINDS.get(spec.kind,spec.kind) if spec else None)),("Cel",e(target)),("Odczyt",e(when(r["observed_at"])))]
        items.append(Item("services",r["check_id"],r["check_id"],KINDS.get(spec.kind,spec.kind) if spec else "—",
                          str(r["state"]),r["reason"],r["observed_at"],details))
    return items


def agent_items(agents):
    items=[]
    for r in agents:
        version=r["agent_version"] if r["source_available"] and r["display_state"]!=State.STALE else None
        details=[("Stan",state(r["display_state"])),("Powód",reason(r["display_reason"])),("Wersja",e(version)),
                 ("Ostatni heartbeat",e(when(r["last_seen_at"]))),("Odczyt",e(when(r["observed_at"])))]
        items.append(Item("sentinel",str(r.get("host_id",r["hostname"])),r["hostname"],"agent",str(r["display_state"]),
                          r["display_reason"],r["observed_at"],details))
    return items


def automation_items(automation):
    items=[]
    for r in automation:
        external=bool(r.get("external"))
        unplanned=bool(r.get("automation_only")) and not external
        if external:
            name=f'vzdump {r["plan_id"]} (poza planami Proxmox)'
        elif unplanned:
            name=f'vzdump bez harmonogramu ({r.get("runs_seen")} w historii)'
        else:
            name=f'vzdump {r["plan_id"]} / {r["vmid"]}'
        details=[("Stan",state(r["display_state"])),("Powód",reason(r["display_reason"])),("Harmonogram",e(r.get("schedule"))),
                 ("Termin",e(when(r.get("due_at")))),("Ostatni przebieg",e(when(r.get("last_run_at")))),
                 ("Wynik",e(r.get("last_run_status"))),("Odczyt",e(when(r["observed_at"])))]
        if external:
            details.insert(3,("Przebiegi w oknie",e(r.get("runs_seen"))))
        informational=unplanned and bool(r.get("informational"))
        if informational:
            details.append(("Uwaga",'<span class="muted">Informacyjnie: bez harmonogramu nie da się ocenić terminowości. Pokazane w „Lukach monitoringu”, nie wpływa na stan ogólny.</span>'))
        items.append(Item("automation",f'{r["plan_id"]}/{r["vmid"]}',name,
                          "harmonogram nieznany" if unplanned else f'vzdump · {r.get("schedule") or "—"}',
                          str(r["display_state"]),r["display_reason"],r["observed_at"],details,
                          css=" info" if informational else "",informational=informational))
    return items


def event_items(events):
    items=[]
    for r in events:
        closed=r["closed_at"] is not None
        details=[("Stan",state(r["state"])+(' <span class="muted">(zamknięty)</span>' if closed else "")),
                 ("Powód",reason(r["reason"])),("Otwarty",e(when(r["opened_at"]))),("Zamknięty",e(when(r["closed_at"]))),
                 ("Wpływ",e(r["suppressed_by"] or "—")),("Powiadomienie",e(r["delivery_state"]))]
        items.append(Item("events",str(r["id"]),f'BMS-{r["id"]:06d} · {r["check_id"]}',"zamknięty" if closed else "aktywny",
                          str(r["state"]),r["reason"],r["closed_at"] if closed else r["opened_at"],details,css=" closed" if closed else ""))
    return items


# ---------------------------------------------------------------- rendering

def row(item,now):
    metrics=f'<span class="metrics">{"".join(item.metrics or ())}</span>'
    summary=(f'{badge(item.state)}<span><span class="name">{e(item.name)}</span>'
             f'<span class="sub">{e(item.kind)} · {short_reason(item.reason)}</span></span>{metrics}{ago(item.observed_at,now)}')
    details=''.join(f'<dt>{e(k)}</dt><dd>{v}</dd>' for k,v in item.details)
    return (f'<details class="row{item.css}" id="{e(item.section)}-{e(item.key)}"><summary>{summary}</summary>'
            f'<div class="more"><dl>{details}</dl>{item.form}</div></details>')


def row_list(items,now,empty='Brak dostępnych danych. Nie oznacza to sprawności.'):
    if not items:
        return f'<div class="list"><p class="empty">{e(empty)}</p></div>'
    return '<div class="list">'+''.join(row(i,now) for i in items)+'</div>'


def attention(items,now):
    """Problems grouped by section, state and reason: '3 objects waiting for policy' is one row."""
    groups={}
    for item in items:
        if item.state in QUIET or item.informational:continue
        groups.setdefault((item.section,item.state,item.reason),[]).append(item)
    ordered=sorted(groups.items(),key=lambda g:(severity(g[0][1]),-len(g[1]),SOURCES.index(g[0][0]) if g[0][0] in SOURCES else 9))
    out=[]
    for (section,st,why),members in ordered:
        label=dict(SECTIONS)[section]
        seen=oldest(m.observed_at for m in members)
        if len(members)==1:
            m=members[0]
            out.append(f'<a class="line" href="/{section}#{e(section)}-{e(m.key)}">{badge(st)}<span><span class="name">{e(m.name)}</span>'
                       f'<span class="sub">{e(label)} · {short_reason(why)}</span></span><span class="metrics"></span>{ago(seen,now)}</a>')
            continue
        noun=plural(len(members),"obiekt","obiekty","obiektów")
        names=''.join(f'<li><a href="/{section}#{e(section)}-{e(m.key)}">{e(m.name)}</a></li>' for m in members)
        out.append(f'<details class="row group"><summary>{badge(st)}<span><span class="name">{e(label)}: {len(members)} {noun}</span>'
                   f'<span class="sub">{short_reason(why)}</span></span><span class="metrics"></span>{ago(seen,now)}</summary>'
                   f'<div class="more"><p>{reason(why)}</p><ul class="names">{names}</ul></div></details>')
    if not out:
        return '<div class="list"><p class="empty">Brak obiektów z problemem lub brakiem danych w skonfigurowanych źródłach.</p></div>'
    return '<div class="list">'+''.join(out)+'</div>'


def tile(section,items,configured,now):
    label=dict(SECTIONS)[section]
    if not configured:
        return (f'<a class="tile" href="/{section}"><span class="h">{gap_badge()}<span>{e(label)}</span></span>'
                f'<span class="counts">Luka: źródło nieskonfigurowane</span><span class="when">nie wpływa na stan ogólny</span></a>')
    values=[i.state for i in items if not i.informational]
    counts=''.join(f'<span class="{key}">{short} <b>{sum(v in members for v in values)}</b></span>' for key,short,members in BUCKETS)
    seen=oldest(i.observed_at for i in items)
    return (f'<a class="tile" href="/{section}"><span class="h">{badge(summary_state(values))}<span>{e(label)}</span></span>'
            f'<span class="counts">{counts}</span><span class="when">najstarszy odczyt: {ago(seen,now) if seen else "brak"}</span></a>')


def explain(by_section,configured):
    """Why the overall state is not OK, in one line."""
    parts=[]
    for section in SOURCES:
        label=dict(SECTIONS)[section]
        if not configured[section]:
            continue  # a monitoring gap, listed separately
        items=[i for i in by_section[section] if not i.informational]
        if not items:
            parts.append(f"{label}: brak obiektów")
            continue
        bad={}
        for i in items:
            if i.state not in QUIET+("MAINTENANCE",):
                bad[norm(i.state)]=bad.get(norm(i.state),0)+1
        if bad:
            parts.append(f"{label}: "+", ".join(f"{n} {LABELS[k].lower()}" for k,n in sorted(bad.items(),key=lambda kv:severity(kv[0]))))
    return "; ".join(parts)


def gap_badge():
    return '<span class="b GAP" role="img" aria-label="Luka monitoringu" title="Luka monitoringu">⊘</span>'


def monitoring_gaps(settings,configured,backups,automation):
    """What BMS knowingly does not see: (name, reason, what would close it). Never an object state."""
    gaps=[]
    for key in SOURCES:
        if not configured[key]:
            gaps.append((f"{dict(SECTIONS)[key]}: źródło nieskonfigurowane","BMS nie ma odczytu z tego źródła.",SOURCE_GAPS[key]))
    hidden=[r for r in backups if r.get("archive_reason")=="backup_catalog_not_permitted"]
    if hidden:
        gaps.append((f"Archiwa kopii: obecność niezweryfikowana ({len(hidden)} {plural(len(hidden),'plan','plany','planów')})",
                     "Lista archiwów w Proxmox wymaga uprawnień poziomu zapisu (VM.Backup, Datastore.AllocateSpace). "
                     "Token BMS jest i pozostaje tylko do odczytu; plany są oceniane z historii zadań vzdump.",
                     "Niezależna weryfikacja archiwów (np. okresowy test odtworzenia) — bez nadawania uprawnień zapisu."))
    for r in automation:
        if r.get("informational"):
            gaps.append((f'Uruchomienia vzdump bez harmonogramu ({r.get("runs_seen")} w historii)',
                         "Zadania vzdump spoza planów Proxmox i spoza zadeklarowanych zadań; terminowości nie da się ocenić.",
                         "Zadeklaruj zadanie w [[proxmox.external_vzdump]] albo przestań uruchamiać je ręcznie."))
    gaps+=[(g.name,g.reason,g.close) for g in settings.known_gaps]
    return gaps


def gap_list(gaps):
    if not gaps:
        return '<div class="list"><p class="empty">Brak znanych luk monitoringu.</p></div>'
    return '<div class="list">'+''.join(
        f'<details class="row gap"><summary>{gap_badge()}<span><span class="name">{e(name)}</span>'
        f'<span class="sub">{e(why)}</span></span><span class="metrics"></span><span class="age"></span></summary>'
        f'<div class="more"><dl><dt>Powód</dt><dd>{e(why)}</dd><dt>Co zamknie lukę</dt><dd>{e(close)}</dd></dl></div></details>'
        for name,why,close in gaps)+'</div>'


def missing_backup_plans(machines,backups):
    covered={str(r.get("vmid")) for r in backups}
    return [r for r in machines if r["kind"] in ("qemu","lxc") and r["expected_state"]=="running"
            and r["object_id"].rsplit("/",1)[-1] not in covered]


def nav_links(section,counts):
    out=[]
    for key,label in SECTIONS:
        count=counts.get(key)
        bubble=f'<span class="n {count[1]}" aria-label="{count[0]} wymaga uwagi">{count[0]}</span>' if count and count[0] else ""
        out.append(f'<a href="/{key}"'+(' aria-current="page"' if key==section else '')+f'><span>{e(label)}</span>{bubble}</a>')
    return ''.join(out)


def page(scheduler,section,csrf,channels):
    now=utc_now()
    settings=scheduler.settings
    configured=configured_sources(settings)
    machines=get_machines(scheduler,now)
    machines=sorted(machines,key=lambda r:(severity(r["display_state"]),r["kind"] not in ("qemu","lxc"),r["name"]))
    guest_names={r["object_id"].rsplit("/",1)[-1]:r["name"] for r in machines if r["kind"] in ("qemu","lxc")}
    backups=by_severity(get_backups(scheduler,now),"state")
    specs={s.check_id:s for s in settings.services}
    by_section={"machines":machine_items(machines,csrf),
                "backups":backup_items(backups,guest_names),
                "services":service_items(by_severity(get_services(scheduler,now),"state"),specs),
                "sentinel":agent_items(by_severity(get_agents(scheduler,now),"display_state")),
                "automation":automation_items(by_severity(get_automation(scheduler,now),"display_state"))}
    events=get_events(scheduler)
    active=[r for r in events if r["closed_at"] is None]
    counts={}
    for key,items in by_section.items():
        bad=[i.state for i in items if i.state not in QUIET and not i.informational]
        counts[key]=(len(bad),norm(summary_state(bad)) if bad else "OK")
    counts["events"]=(len(active),norm(summary_state([r["state"] for r in active])) if active else "OK")
    title=dict(SECTIONS)[section]
    if section=="dashboard":
        # Overall = worst state of what IS monitored; gaps are listed, not folded into the state.
        monitored=[summary_state([i.state for i in by_section[k] if not i.informational]) for k in SOURCES if configured[k]]
        overall=summary_state(monitored+[r["state"] for r in active if not r["suppressed_by"]]) if monitored else State.UNKNOWN
        bms=State.OK if scheduler.healthy() else State.UNKNOWN
        gaps=monitoring_gaps(settings,configured,backups,get_automation(scheduler,now))
        why=explain(by_section,configured) if overall!=State.OK else ""
        gap_text=f' · {len(gaps)} {plural(len(gaps),"luka","luki","luk")} monitoringu' if gaps else ""
        content=(f'<div class="status">{badge(overall)}<span>Stan ogólny: {state(overall)}{e(gap_text)}</span>'
                 f'<span>{badge(bms)} BMS: {state(bms)}</span><span class="muted small">widok {e(when(now))}</span>'
                 +(f'<span class="why">{e(why)}</span>' if why else "")+'</div>')
        content+='<div class="tiles summary">'+''.join(tile(k,by_section[k],configured[k],now) for k in SOURCES)+'</div>'
        content+='<h2>Wymagają uwagi</h2>'+attention([i for k in SOURCES for i in by_section[k]],now)
        content+='<h2>Luki monitoringu</h2>'+gap_list(gaps)
        content+='<h2>Aktywne incydenty</h2>'+row_list(event_items(active),now,"Brak aktywnych incydentów.")
        content+='<p class="muted small">Kontrole z perspektywy BMS, nie internetu. Brak danych nigdy nie jest liczony jako sprawność.</p>'
    elif section=="machines":
        content='<p class="muted small">Dotknij wiersza, aby zobaczyć szczegóły i politykę. Dla VM dysk to główny system plików (/), gdy agent gościa go raportuje. „—” to brak danych, nie 0%.</p>'
        content+=row_list(by_section["machines"],now,"Brak danych z Proxmox." if configured["machines"] else "Źródło Proxmox nie jest skonfigurowane.")
    elif section=="backups":
        content='<p class="muted small">Obecność archiwum nie potwierdza możliwości odtworzenia.</p>'
        content+=row_list(by_section["backups"],now,"Brak danych o kopiach." if configured["backups"] else "Odczyt kopii zapasowych nie jest skonfigurowany.")
        uncovered=missing_backup_plans(machines,backups) if configured["backups"] and backups else []
        if uncovered:
            names=", ".join(f'{r["name"]} ({r["object_id"].rsplit("/",1)[-1]})' for r in uncovered)
            content+=f'<p class="muted small">Maszyny z polityką „Uruchomiona” bez żadnego planu kopii w Proxmox: {e(names)}.</p>'
    elif section=="services":
        content=row_list(by_section["services"],now,"Brak skonfigurowanych kontroli usług.")
    elif section=="sentinel":
        if not configured["sentinel"]:
            content='<div class="list"><p class="empty">Źródło Sentinel nie jest skonfigurowane (brak tokenu Hubu tylko do odczytu). Stan agentów: brak danych.</p></div>'
        else:
            content=row_list(by_section["sentinel"],now)
    elif section=="automation":
        content='<p class="muted small">Źródło: historia zadań vzdump w Proxmox (tylko odczyt). Inne automatyzacje (cron, timery systemd) nie mają zweryfikowanego źródła.</p>'
        content+=row_list(by_section["automation"],now,"Brak danych o automatyzacjach." if configured["automation"] else "Odczyt automatyzacji nie jest skonfigurowany.")
    elif section=="events":
        content=row_list(event_items(events),now,"Brak zarejestrowanych incydentów.")
    else:
        channel_labels={"idle":"Brak oczekujących powiadomień","SENT":"Wysłano","RETRY":"Ponowienie","FAILED":"Błąd","UNCERTAIN":"Dostarczenie niepewne","credentials_unavailable":"Brak danych dostępu","sent":"Wysłano sygnał","failed":"Błąd wysyłki","scheduler_not_ready":"Scheduler niegotowy","worker_error":"Błąd kanału"}
        rows=[("Telegram",channel_labels.get(channels.get("telegram"),"Nie skonfigurowano" if settings.telegram is None else "Oczekuje")),
              ("Watchdog",channel_labels.get(channels.get("watchdog"),"Nie skonfigurowano" if settings.watchdog is None else "Oczekuje"))]
        rows+=[(dict(SECTIONS)[k],"skonfigurowane" if configured[k] else "nieskonfigurowane") for k in SOURCES]
        content=('<p>Konfiguracja źródeł i sekretów jest przechowywana lokalnie. Politykę oczekiwanego stanu maszyny można zmienić w zakładce Maszyny, '
                 'o ile nie jest ustawiona w pliku konfiguracji.</p><div class="list"><dl class="more" style="padding:12px">'
                 +''.join(f'<dt>{e(k)}</dt><dd>{e(v)}</dd>' for k,v in rows)+'</dl></div>')
    links=nav_links(section,counts)
    return ('<!doctype html><html lang="pl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{e(title)} · BMS</title><style>{CSS}</style></head><body>'
            f'<header class="top"><a class="brand" href="/">BLACKSERV MONITORING</a>'
            f'<details class="menu"><summary>{e(title)}</summary><nav aria-label="Nawigacja">{links}</nav></details></header>'
            f'<div class="layout"><nav class="side" aria-label="Nawigacja boczna">{links}</nav><main><h1>{e(title)}</h1>{content}'
            '<footer>Tryb monitorowania: odczyt i powiadomienia. Bez automatycznych napraw.</footer></main></div></body></html>')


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
        allowed={str(request.base_url).rstrip("/")}|({cfg.public_origin} if cfg.public_origin else set())
        if origin is not None and origin not in allowed:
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
            machine=next((r for r in get_machines(scheduler,utc_now()) if r["object_id"]==key and r["kind"] in ("qemu","lxc")),None)
            if machine is None:
                raise ValueError("invalid machine")
            if machine["policy_source"]=="config":
                return PlainTextResponse("Polityka tej maszyny jest ustawiona w konfiguracji.",status_code=409,headers=HEADERS)
            scheduler.store.set_expected_state(key,form["expected_state"][0])
        except (ValueError,KeyError):
            return PlainTextResponse("Nieprawidłowe dane.",status_code=400,headers=HEADERS)
        return RedirectResponse("/machines",status_code=303,headers=HEADERS)
