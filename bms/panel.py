"""Authenticated, server-rendered Polish operator panel. No arbitrary target execution.

v0.3 "premium" layout: dark cards, a status ring, 24 h strips and sparklines drawn from stored
samples, server-rendered SVG only. No JavaScript: navigation and expansion use <details>.
v0.4: machines are one table; the selected machine (?m=<object_id>) opens in a separate panel
above it, so no row or card is ever stretched by expanded details. Missing
data is always shown as missing ("Brak danych", grey, dashed "?"), never as OK, green or 0%.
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
import sqlite3
import zlib
from urllib.parse import parse_qs, quote, urlsplit
from zoneinfo import ZoneInfo
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, PlainTextResponse, Response
from .models import State, utc_now, validate_id
from .inventory import machine_state, usage, usage_state, usage_level, ram_includes_cache, USAGE_WARNING, USAGE_CRITICAL
from .guest_memory import memory_view
from .adapters.sentinel import assess_agent
from .operator_settings import agent_settings
from .panel_style import CSS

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
         "agent_state_unknown":"Nieznany stan agenta.","agent_revoked":"Agent odwołany.","agent_disabled":"Agent wyłączony.","expected_offline":"Planowo wyłączony.",
         "sentinel_inventory_unavailable":"Lista agentów niedostępna.",
         "guest_telemetry_received":"Telemetria gości odebrana.","guest_telemetry_partial":"Telemetria gości odebrana częściowo.",
         "guest_telemetry_unauthorized":"Telemetria gości: brak autoryzacji.","guest_telemetry_unavailable":"Telemetria gości niedostępna.",
         "guest_telemetry_missing":"Telemetria gości: brak danych.",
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
         "automation_evidence_invalid":"Nieprawidłowe dane historii zadań.","automation_source_stale":"Odczyt historii zadań jest nieaktualny.",
         "usage_high":"Zajęcie zasobu od 80% (próg obserwacji).","usage_critical":"Zajęcie zasobu od 90% (próg krytyczny)."}
# One-line versions for list rows; the full sentence stays in the expanded details.
SHORT={"backup_catalog_not_permitted":"Brak wglądu w listę archiwów (uprawnienia tokenu)",
       "policy_pending":"Czeka na politykę stanu","automation_schedule_unknown":"Uruchomienia poza planami",
       "probe_timeout":"Brak odpowiedzi w czasie kontroli","no_observation":"Jeszcze nie sprawdzono",
       "observation_stale":"Odczyt nieaktualny","expected_state":"Stan zgodny","expected_offline":"Planowo wyłączony",
       "http_contract_met":"HTTP zgodny","tcp_connected":"TCP połączone","tls_verified":"TLS zweryfikowany",
       "dns_resolved":"DNS zgodny","backup_present":"Kopia w terminie","automation_completed":"Wykonano w terminie",
       "automation_disabled":"Celowo wyłączone","backup_disabled":"Plan celowo wyłączony",
       "backup_job_completed":"Zadanie w terminie","automation_missed":"Brak uruchomienia w oknie",
       "usage_high":"Zajęcie od 80%","usage_critical":"Zajęcie od 90%"}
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
# The stylesheet lives in panel_style.py (one design system, delimited sections).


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


# Inline SVG icons (24x24, stroke only, no external assets). Decorative: the state is always in text/aria too.
ICONS={"machines":'<rect x="3" y="4" width="18" height="6.5" rx="2"></rect><rect x="3" y="13.5" width="18" height="6.5" rx="2"></rect><path d="M7 7.25h.01M7 16.75h.01"></path>',
       "backups":'<rect x="3" y="4" width="18" height="5" rx="1.5"></rect><path d="M5 9v9a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9M10 13h4"></path>',
       "services":'<circle cx="12" cy="12" r="9"></circle><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"></path>',
       "sentinel":'<path d="M12 3l7.5 3v5.5c0 4.5-3.2 8-7.5 9.5-4.3-1.5-7.5-5-7.5-9.5V6z"></path><path d="M9 12l2 2 4-4"></path>',
       "automation":'<circle cx="12" cy="12" r="8.5"></circle><path d="M12 7.5V12l3 2"></path>',
       "lxc":'<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"></path><path d="M12 12l8-4.5M12 12v9M12 12L4 7.5"></path>',
       "vm":'<rect x="3" y="4" width="18" height="12" rx="2"></rect><path d="M8 20h8M12 16v4"></path>',
       "host":'<rect x="4" y="3" width="16" height="18" rx="2"></rect><path d="M8 7h8M8 11h8M8 15h3"></path>',
       "storage":'<ellipse cx="12" cy="6" rx="8" ry="3"></ellipse><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"></path>'}
KIND_ICON={"LXC":"lxc","VM":"vm","Węzeł":"host","Storage":"storage"}


def icon(name,level="",small=False):
    paths=ICONS.get(name)
    if not paths:return ""
    tone=f" {level}" if level in ("WARNING","CRITICAL","UNKNOWN","STALE") else ""
    return (f'<span class="ico{" sm" if small else ""}{tone}" aria-hidden="true">'
            f'<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">{paths}</svg></span>')


PILL_KINDS=("OK","WARNING","CRITICAL","UNKNOWN","STALE","CLOSED","DISABLED","GAP")


def pill(kind,label,spoken=None):
    """Shared status pill (dot + label). The label carries the meaning; colour only tints it."""
    assert kind in PILL_KINDS
    extra=f' role="img" aria-label="{e(spoken)}"' if spoken else ""
    return f'<span class="pill {kind}"{extra}><i></i>{e(label)}</span>'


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


def capped(value,cached=False):
    """Threshold level name of one value; cache-inclusive RAM never goes above WARNING."""
    level=usage_state(value)
    return ("WARNING" if cached and level==State.CRITICAL else level.value)


# ---------------------------------------------------------------- data

def guest_agents(scheduler):
    """{object_id: stored agent row or None} for guests mapped to a Sentinel host in the configuration."""
    cfg=scheduler.settings.guest_telemetry
    if not cfg:
        legacy = scheduler.settings.sentinel
        return dict.fromkeys(object_id for object_id, _ in legacy.guest_hosts) if legacy else {}
    if not cfg.guest_hosts:
        return {}
    by_mapping = {(a.get("object_id"), a["host_id"]): a for a in scheduler.store.agents(cfg.source_id)}
    return {object_id: by_mapping.get((object_id, host_id)) for object_id, host_id in cfg.guest_hosts}


def ram_view(r):
    """MemoryView of a get_machines row (rows built elsewhere fall back to the Proxmox value)."""
    return r.get("memory") or memory_view(r["kind"],r["display_metrics"])


def get_machines(scheduler,now):
    source=scheduler.settings.proxmox
    if not source: return []
    result=[]
    guests=guest_agents(scheduler)
    max_age=scheduler.settings.guest_telemetry.guest_memory_max_age if scheduler.settings.guest_telemetry else 180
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
        shown=row["metrics"] if fresh else {}
        # RAM: fresh guest measurement (Sentinel MemAvailable) when mapped, else Proxmox, labelled as fallback.
        memory=memory_view(row["kind"],shown,guests.get(row["object_id"]),now,max_age,mapped=row["object_id"] in guests)
        if fresh:
            # Resource thresholds: WARNING from 80 %, CRITICAL from 90 %. They never hide a CRITICAL
            # policy result and never turn missing data or an intended state into a problem-free one.
            cpu,_,disk=usage(row["metrics"])
            level=usage_level(cpu,memory.ram,disk,ram_cached=memory.capped)
            if level in (State.WARNING,State.CRITICAL) and (st==State.OK or (level==State.CRITICAL and st!=State.CRITICAL)):
                st,why=level,"usage_critical" if level==State.CRITICAL else "usage_high"
        result.append(dict(row,expected_state=expected,policy_source="config" if configured else "panel",
                           display_state=st,display_reason=why,display_metrics=shown,memory=memory))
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
    if not scheduler.settings.sentinel: return []
    cfg=agent_settings(scheduler.settings.sentinel,scheduler.operator_settings["agents"])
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
# Each object becomes an Item: one card or row on its tab and, when not OK, one entry on the dashboard.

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
    note: str | None = None      # dynamic one-line reason (e.g. "RAM 89% ≥ 80%"), escaped on output
    group: str = ""
    strip: str = ""
    object_id: str | None = None
    ram_cached: bool = False
    ram_fallback: bool = False   # mapped guest without a fresh Sentinel reading: Proxmox RAM shown instead
    values: tuple = (None,None,None)  # cpu, ram, disk percent for the machine table
    storage: bool = False
    spark: str = ""              # compact 24 h sparkline (CPU, or "Zajęte" for storage)


def usage_note(cpu,ram,disk,storage=False,ram_cached=False,ram_label=None):
    """Worst resource at or above the warning threshold, as one short line."""
    ram_label=ram_label or ("RAM z cache" if ram_cached else "RAM")
    names=(("Zajęte",disk,False),) if storage else (("CPU",cpu,False),(ram_label,ram,ram_cached),("Dysk",disk,False))
    hits=[(capped(value,cached)=="CRITICAL",value,label) for label,value,cached in names if value is not None and value>=USAGE_WARNING]
    if not hits:return None
    crit,value,label=max(hits)
    return f"{label} {value:.0f}% ≥ {USAGE_CRITICAL if crit else USAGE_WARNING:.0f}%"


GUEST_MEMORY_REASONS={"guest_memory_stale":"dane z gościa są nieaktualne",
    "guest_memory_missing":"Sentinel nie przekazuje pamięci tego gościa",
    "guest_memory_not_linux":"gość nie jest systemem Linux",
    "guest_memory_source_unavailable":"źródło Sentinel jest niedostępne"}


def ram_lines(mv,m,kind):
    """(absolute, notes) for the RAM resource. absolute: 'used z total' text (no percentage: the card shows it once);
    notes: (label, html) rows explaining where the figure comes from, only when it is not the plain Proxmox reading."""
    proxmox_abs=f'{size(m.get("memory_used_bytes"))} z {size(m.get("memory_capacity_bytes"))}'
    proxmox=e(f'{percent(m.get("memory_used_bytes"),m.get("memory_capacity_bytes"))} · {proxmox_abs}')
    with_cache=ram_includes_cache(kind)
    if mv.source=="proxmox":
        notes=([("RAM (Proxmox, z cache)",'obejmuje cache gościa; brak odczytu z gościa przez token tylko do odczytu, '
                 'więc sam RAM daje najwyżej stan obserwacji')] if mv.capped else [])
        return proxmox_abs,notes
    if mv.source=="guest":
        g=mv.guest
        if g.swap_total is None:
            swap='— <span class="muted">brak danych (Sentinel nie raportuje swapu)</span>'
        elif g.swap_total==0:
            swap='<span class="muted">brak swapu w gościu</span>'
        else:
            swap=e(f'{g.swap:.1f}% · {size(g.swap_total-g.swap_free)} z {size(g.swap_total)}')
        return (f'dostępne {size(g.available)} z {size(g.total)}',
                [("RAM gościa (presja)",f'Sentinel, 100·(1 − MemAvailable/MemTotal), pomiar {e(when(g.measured_at))}'),
                 ("Swap gościa",swap),
                 ("RAM (Proxmox)",proxmox+(' <span class="muted">— obejmuje cache gościa; tylko informacyjnie, nie wpływa na stan</span>'
                                           if with_cache else ' <span class="muted">— tylko informacyjnie</span>'))])
    why=GUEST_MEMORY_REASONS.get(mv.guest_reason,"brak świeżych danych z gościa")
    return proxmox_abs,[("RAM Proxmox (zastępczo)",f'{e(why)}; to nie jest potwierdzona presja pamięci gościa'
                         +(' (obejmuje cache gościa, więc najwyżej stan obserwacji)' if mv.capped else '')),
                        ("RAM gościa",f'— <span class="muted">{e(why)}</span>'),
                        ("Swap gościa",'— <span class="muted">brak danych</span>')]


def machine_items(machines,csrf):
    items=[]
    for r in machines:
        cpu,_,disk=usage(r["display_metrics"])
        m=r["display_metrics"]
        mv=ram_view(r)
        ram,cached=mv.ram,mv.capped
        guest=r["kind"] in ("qemu","lxc")
        storage=r["kind"]=="storage"
        details=[("Stan",state(r["display_state"])),("Powód",reason(r["display_reason"])),
                 ("Identyfikator",e(r["object_id"])),("Stan rzeczywisty",e(LABELS.get(r["actual_state"],r["actual_state"])))]
        if guest:
            source="konfiguracja" if r["policy_source"]=="config" else "panel"
            details.append(("Oczekiwany stan",f'{e(LABELS[r["expected_state"]])} <span class="muted">({source})</span>'))
        details+=[("Czas działania",e(duration(m.get("uptime_seconds")))),("Odczyt",e(when(r["observed_at"])))]
        form=""
        if guest and r["policy_source"]=="config":
            form='<p class="muted small">Polityka ustawiona w konfiguracji BMS; zmiana tylko w pliku konfiguracji.</p>'
        elif guest:
            options=''.join(f'<option value="{key}"'+(' selected' if key==r["expected_state"] else '')+f'>{e(LABELS[key])}</option>' for key in ("pending","running","stopped","any"))
            form=(f'<form method="post" action="/machine-policy"><input type="hidden" name="csrf" value="{e(csrf)}">'
                  f'<input type="hidden" name="object_id" value="{e(r["object_id"])}">'
                  f'<select name="expected_state" aria-label="Oczekiwany stan">{options}</select><button>Zapisz politykę</button></form>')
        metrics=[]  # resources live in the detail "Zasoby" block (detail_resources), not in Item.details
        note=usage_note(cpu,ram,disk,storage,cached,mv.label) if r["display_reason"] in ("usage_high","usage_critical") else None
        items.append(Item("machines",r["object_id"],r["name"],KINDS.get(r["kind"],r["kind"]),str(r["display_state"]),
                          r["display_reason"],r["observed_at"],details,metrics,form,note=note,
                          object_id=r["object_id"],ram_cached=cached and ram is not None,values=(cpu,ram,disk),storage=storage,
                          ram_fallback=mv.source=="proxmox_fallback" and ram is not None))
    return items


def backup_items(backups,guest_names):
    items=[]
    for r in backups:
        vmid=r.get("vmid")
        guest=guest_names.get(str(vmid))
        off=pill("DISABLED","wyłączony") if r.get("reason")=="backup_disabled" else ""
        details=[("Stan",state(r["state"])+(" "+off if off else "")),("Powód",reason(r.get("reason"))),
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
                          str(r["state"]),r["reason"],r["observed_at"],details,group=str(r.get("object_id") or "—")))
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
        off=pill("DISABLED","wyłączony") if r["display_reason"]=="automation_disabled" else ""
        details=[("Stan",state(r["display_state"])+(" "+off if off else "")),("Powód",reason(r["display_reason"])),("Harmonogram",e(r.get("schedule"))),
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
        details=[("Stan",state(r["state"])+(" "+pill("CLOSED","zamknięty") if closed else "")),
                 ("Powód",reason(r["reason"])),("Otwarty",e(when(r["opened_at"]))),("Zamknięty",e(when(r["closed_at"]))),
                 ("Wpływ",e(r["suppressed_by"] or "—")),("Powiadomienie",e(r["delivery_state"]))]
        items.append(Item("events",str(r["id"]),f'BMS-{r["id"]:06d} · {r["check_id"]}',"zamknięty" if closed else "aktywny",
                          str(r["state"]),r["reason"],r["closed_at"] if closed else r["opened_at"],details,css=" closed" if closed else ""))
    return items


# ---------------------------------------------------------------- history: 24 h strips and sparklines
# Built only from stored samples. An hour without any sample is "no data" (grey), never green.

HOUR=3600
DAY=86400
STRIP_LABELS={"OK":"sprawnie","WARNING":"obserwacja","CRITICAL":"krytycznie","UNKNOWN":"brak danych","NODATA":"brak próbek"}


def bucket(value):
    """Strip/ring bucket of a state: intended states count as OK, STALE as UNKNOWN."""
    raw=norm(value)
    return {"EXPECTED_OFFLINE":"OK","MAINTENANCE":"OK","STALE":"UNKNOWN"}.get(raw,raw)


def worst(values):
    for candidate in ("CRITICAL","WARNING","UNKNOWN","OK"):
        if candidate in values:return candidate
    return "NODATA"


def hourly(samples,now):
    """samples: iterable of (observed_at, state). Returns 24 worst states, oldest hour first; NODATA if empty."""
    start=now-DAY
    hours=[set() for _ in range(24)]
    for at,value in samples:
        if type(at) in (int,float) and start<=at<=now:
            hours[min(23,int((at-start)//HOUR))].add(bucket(value))
    return [worst(h) for h in hours]


def strip(states,label,now,small=False):
    start=now-DAY
    counts={}
    bars=[]
    for i,value in enumerate(states):
        counts[value]=counts.get(value,0)+1
        frm=datetime.fromtimestamp(start+i*HOUR,ZoneInfo("Europe/London")).strftime("%H:%M")
        bars.append(f'<i class="{value}" title="{frm} +1 godz.: {STRIP_LABELS[value]}"></i>')
    spoken=", ".join(f"{n} godz. {STRIP_LABELS[k]}" for k,n in sorted(counts.items(),key=lambda kv:("CRITICAL","WARNING","UNKNOWN","NODATA","OK").index(kv[0])))
    return (f'<span class="strip{" sm" if small else ""}" role="img" aria-label="{e(label)}, ostatnie 24 godziny: {e(spoken)}">'
            f'<span class="bars">{"".join(bars)}</span><span class="sc" aria-hidden="true">24 H</span></span>')


def judged_machine_sample(row,kind,expected,guest_ram=None):
    """State of one stored machine sample, judged with today's policy and thresholds.
    guest_ram: guest memory pressure measured (Sentinel) close to this sample; it replaces the Proxmox RAM."""
    actual=row["actual_state"]
    if kind in ("qemu","lxc"):
        st,_=machine_state(actual,expected,True) if expected in ("pending","running","stopped","any") else (State.UNKNOWN,"")
    else:
        st=State.OK if actual in ("online","available") else State.UNKNOWN
    # Stored machine RAM is Proxmox's value (for a VM: guest cache included) -> capped at WARNING like the
    # live view, unless a fresh guest measurement exists for that moment.
    if guest_ram is not None:
        level=usage_level(row["cpu"],guest_ram,row["disk"])
    else:
        level=usage_level(row["cpu"],row["ram"],row["disk"],ram_cached=ram_includes_cache(kind))
    if level in (State.WARNING,State.CRITICAL) and (st==State.OK or level==State.CRITICAL):
        return level
    return st


def severity_rank(value):
    return -severity(value)


def machine_history(store,machines,now,max_age=180):
    """{object_id: [(observed_at,state)]} for the last 24 h."""
    if not machines:return {}
    meta={r["object_id"]:(r["kind"],r["expected_state"]) for r in machines}
    out={}
    source=machines[0]["source_id"]
    guest={}
    for g in store.object_history("guest_memory",now-DAY-max_age):
        guest.setdefault(g["object_id"],[]).append((g["observed_at"],g["ram"]))
    for row in store.object_history("machines",now-DAY):
        if row["object_id"] in meta and row["object_id"].startswith(source+"/"):
            kind,expected=meta[row["object_id"]]
            pressure=nearest_guest(guest.get(row["object_id"]),row["observed_at"],max_age)
            out.setdefault(row["object_id"],[]).append((row["observed_at"],judged_machine_sample(row,kind,expected,pressure)))
    return out


def nearest_guest(samples,at,max_age):
    """Latest guest pressure measured at most max_age before `at` (samples sorted by time), else None."""
    best=None
    for observed,value in samples or ():
        if observed>at:break
        if at-observed<max_age:best=value
    return best


def section_history(scheduler,section,machines_hist,now):
    store=scheduler.store
    if section=="machines":
        return [s for samples in machines_hist.values() for s in samples]
    if section in ("backups","automation"):
        source=scheduler.settings.proxmox
        if not source or not source.backup_enabled:return []
        prefix=source.source_id+"/backups/"
        return [(r["observed_at"],r["state"]) for r in store.object_history(section,now-DAY) if r["object_id"].startswith(prefix)]
    if section=="services":
        return [(r["observed_at"],r["state"]) for r in store.check_history([s.check_id for s in scheduler.settings.services],now-DAY)]
    return []


def sparkline(points,now,level,label,name,compact=False):
    """24 h line of one metric with dashed 80 % / 90 % lines. points: [(observed_at, percent)].
    v2: gradient area, round caps, markers on hours >= 80 %, one transparent hit area per hour with a native tooltip.
    compact=True: small row sparkline on a fixed 0-100 % axis without threshold lines (they are unreadable at that size)."""
    W,H,N=(132,34,48) if compact else (318,84,96)
    start=now-DAY
    sums=[[0.0,0] for _ in range(N)]
    hours=[[0.0,0] for _ in range(24)]
    for at,value in points:
        if value is not None and start<=at<=now:
            b=sums[min(N-1,int((at-start)/(DAY/N)))]
            b[0]+=value;b[1]+=1
            h=hours[min(23,int((at-start)//HOUR))]
            h[0]+=value;h[1]+=1
    avg=[s/n if n else None for s,n in sums]
    values=[v for v in avg if v is not None]
    lo=0 if compact else (max(0,int((min(values+[USAGE_WARNING])-8)//10*10)) if values else 70)
    y=(lambda v:round(H-2-max(0,min(100,v))/100*(H-4),1)) if compact else (lambda v:round(H-(max(lo,min(100,v))-lo)/(100-lo)*H,1))
    colour={"CRITICAL":"#ff6b6b","WARNING":"#f5a524"}.get(level,"#9ec5ff")
    uid="sg"+format(zlib.crc32(f"{label}|{name}|{int(compact)}".encode()),"08x")
    parts=[f'<defs><linearGradient id="{uid}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="{colour}" stop-opacity=".34"></stop>'
           f'<stop offset="1" stop-color="{colour}" stop-opacity="0"></stop></linearGradient></defs>']
    if not compact:
        parts+=[f'<line x1="0" x2="{W}" y1="{y(USAGE_WARNING)}" y2="{y(USAGE_WARNING)}" stroke="#f5a524" stroke-opacity=".45" stroke-dasharray="3 4"></line>',
                f'<line x1="0" x2="{W}" y1="{y(USAGE_CRITICAL)}" y2="{y(USAGE_CRITICAL)}" stroke="#ff6b6b" stroke-opacity=".45" stroke-dasharray="3 4"></line>']
    # Consecutive readings are joined; a gap of more than 2 h without samples breaks the line.
    segments=[];current=[];last=None
    for i,v in enumerate(avg):
        if v is None:continue
        if last is not None and i-last>8:
            segments.append(current);current=[]
        current.append((round((i+.5)/N*W,1),y(v)));last=i
    if current:segments.append(current)
    for seg in segments:
        pts=" ".join(f"{x},{yy}" for x,yy in seg)
        if len(seg)>1:
            parts.append(f'<polygon class="ar" points="{seg[0][0]},{H} {pts} {seg[-1][0]},{H}" fill="url(#{uid})"></polygon>')
            parts.append(f'<polyline class="ln" pathLength="1" points="{pts}" fill="none" stroke="{colour}" stroke-width="{1.6 if compact else 2}" stroke-linejoin="round" stroke-linecap="round"></polyline>')
    # How much history there really is: from the first stored reading in the window to now.
    first=min((at for at,value in points if value is not None and start<=at<=now),default=None)
    span=now-first if first is not None else 0
    enough=len(values)>=2 and span>=HOUR
    if first is not None and span<DAY-HOUR:
        # Before the first reading there is no data: hatch it, never draw it as part of the line.
        x0=round(max(0.0,(first-start)/DAY*W),1)
        parts.insert(1,f'<rect x="0" y="0" width="{x0}" height="{H}" fill="#1a2028" fill-opacity=".55"></rect>')
        if x0>=(60 if compact else 90) and enough and not compact:
            parts.append(f'<text x="{x0/2:.1f}" y="{H-8}" text-anchor="middle" fill="#7e8896" font-family="Inter, sans-serif" font-size="11">brak danych</text>')
    if values and (enough or not compact):  # a "no data" sparkline never gets an end marker
        lx,ly=segments[-1][-1]
        parts.append(f'<circle cx="{lx}" cy="{ly}" r="{2.4 if compact else 3.5}" fill="{colour}"></circle>')
    since=history_span(span)
    if not enough:
        text="Za mało danych"+(f" ({since})" if first is not None else "")
        if compact:
            # existing "no data" style: hatched area and the words, never an empty gap
            parts.insert(1,f'<rect x="0" y="0" width="{W}" height="{H}" rx="4" fill="#1a2028" fill-opacity=".55"></rect>')
            parts.append(f'<text x="{W/2}" y="{H/2+3.5}" text-anchor="middle" fill="#8a94a3" font-family="Inter, sans-serif" font-size="10">brak danych</text>')
        else:
            parts.append(f'<text x="{W/2}" y="{H/2+4}" text-anchor="middle" fill="#8a94a3" font-family="Inter, sans-serif" font-size="12">{e(text)}</text>')
        spoken=f"{label} {name}: za mało danych"+(f", historia {since}" if first is not None else ", brak historii")
        trend=text
    else:
        # Hours at or above the warning threshold are marked, then one hit area per hour carries the tooltip.
        for i,(total,n) in enumerate(hours):
            if n and total/n>=USAGE_WARNING:
                mark="#ff6b6b" if total/n>=USAGE_CRITICAL else "#f5a524"
                parts.append(f'<circle cx="{(i+.5)/24*W:.1f}" cy="{y(total/n)}" r="{2 if compact else 2.6}" fill="{mark}" stroke="#111419" stroke-width="1"></circle>')
        for i,(total,n) in enumerate(hours):
            tip=f"{24-i} h temu · "+(f"{total/n:.0f}%" if n else "brak danych")
            parts.append(f'<rect class="sp-hit" x="{i/24*W:.1f}" y="0" width="{W/24:.1f}" height="{H}" fill="transparent"><title>{e(tip)}</title></rect>')
        spoken=f"{label} {name}, historia {since}: z {values[0]:.0f} do {values[-1]:.0f} procent"
        delta=values[-1]-values[0]
        trend=("Rośnie" if delta>=3 else "Spada" if delta<=-3 else "Stabilnie")+f" {since}"
    klass=' class="spk"' if compact else ""
    svg=(f'<svg{klass} width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="{e(spoken)}">'+"".join(parts)+'</svg>')
    return svg,trend


def history_span(seconds):
    """'od 18 min', 'od 3 godz.' or 'od 24 h' — the real length of the stored history."""
    if seconds>=DAY-HOUR/2:
        return "od 24 h"
    if seconds>=HOUR:
        return f"od {int(seconds//HOUR)} godz."
    return f"od {max(1,int(seconds//60))} min"


def ring(counts,total):
    """Status ring. One circle per colour with pathLength=100: the arcs are stacked cumulatively (longest first),
    so every arc is a plain dash from 12 o'clock and the draw-in animates stroke-dashoffset only (CSS).
    The centre shows the OK count; in browsers with @property it counts up, elsewhere it is the static final number."""
    parts=['<circle class="rg t" cx="64" cy="64" r="56" transform="rotate(-90 64 64)"></circle>']
    run=0.0
    cumulative=[]
    for key in ("OK","WARNING","CRITICAL","UNKNOWN"):
        if counts.get(key):
            run+=counts[key]/total*100
            cumulative.append((key,min(run,100.0)))
    for key,end in reversed(cumulative):
        parts.append(f'<circle class="rg {key}" cx="64" cy="64" r="56" pathLength="100" stroke-dasharray="{end:.2f} 100" '
                     f'style="--c:{end:.2f}" transform="rotate(-90 64 64)"></circle>')
    ok=counts.get("OK",0)
    middle=str(ok) if total else "?"
    spoken=(f'{ok} z {total} obiektów sprawnych, {counts.get("WARNING",0)} do obserwacji, '
            f'{counts.get("CRITICAL",0)} krytycznych, {counts.get("UNKNOWN",0)} bez danych') if total else "Brak monitorowanych obiektów: brak danych"
    centre=(f'<span class="rn cu" aria-hidden="true" style="--t:{ok}"><b>{middle}</b><small>z {total} OK</small></span>' if total else
            f'<span class="rn" aria-hidden="true"><b>{middle}</b><small>z {total} OK</small></span>')
    return (f'<div class="ringbox"><svg width="128" height="128" viewBox="0 0 128 128" role="img" aria-label="{e(spoken)}">'+"".join(parts)+f'</svg>{centre}</div>')


def metric_history(store,machines,now):
    """{object_id: [(observed_at, cpu or disk)]} for the last 24 h from stored samples (one query)."""
    kinds={r["object_id"]:r["kind"] for r in machines}
    out={}
    for h in store.object_history("machines",now-DAY):
        kind=kinds.get(h["object_id"])
        if kind is not None:
            out.setdefault(h["object_id"],[]).append((h["observed_at"],h["disk"] if kind=="storage" else h["cpu"]))
    return out


def attach_sparks(items,machines,history,now):
    """One compact sparkline per machine item (all of them, not only those over the threshold)."""
    by_id={r["object_id"]:r for r in machines}
    for item in items:
        r=by_id.get(item.object_id)
        if r is None:continue
        cpu,_,disk=usage(r["display_metrics"])
        label="Zajęte" if item.storage else "CPU"
        value=disk if item.storage else cpu
        svg,_=sparkline(history.get(item.object_id,[]),now,capped(value) if value is not None else "OK",label,item.name,compact=True)
        item.spark=f'<span class="sp" title="{label}, ostatnie 24 godziny">{svg}</span>'


# ---------------------------------------------------------------- rendering

def row(item,now):
    sub=e(item.note) if item.note else short_reason(item.reason)
    summary=(f'{badge(item.state)}<span class="nb"><span class="name">{e(item.name)}</span>'
             f'<span class="sub">{e(item.kind)} · {sub}</span></span>{ago(item.observed_at,now)}')
    details=''.join(f'<dt>{e(k)}</dt><dd>{v}</dd>' for k,v in item.details)
    if item.css==" closed":
        was=LABELS.get(str(item.state),str(item.state))
        summary=(f'<span class="b CLOSED" role="img" aria-label="Zamknięty (był: {e(was)})" title="Zamknięty (był: {e(was)})">○</span>'
                 f'<span class="nb"><span class="name">{e(item.name)}</span>'
                 f'<span class="sub">zamknięty · był: {e(was)} · {sub}</span></span>{ago(item.observed_at,now)}')
        return (f'<details class="row HISTORY closed" id="{e(item.section)}-{e(item.key)}"><summary>{summary}</summary>'
                f'<div class="more"><dl>{details}</dl>{item.form}</div></details>')
    return (f'<details class="row {norm(item.state)}{item.css}" id="{e(item.section)}-{e(item.key)}"><summary>{summary}</summary>'
            f'<div class="more"><dl>{details}</dl>{item.form}</div></details>')


def row_list(items,now,empty='Brak dostępnych danych. Nie oznacza to sprawności.'):
    if not items:
        return f'<p class="empty">{e(empty)}</p>'
    return '<div class="list">'+''.join(row(i,now) for i in items)+'</div>'


def card(body,css="",cap=None,count=None):
    head=f'<h2 class="cap">{e(cap)}'+(f'<span class="c">{e(count)}</span>' if count is not None else "")+'</h2>' if cap else ""
    return f'<section class="card{css}">{head}{body}</section>'


def item_href(section,key):
    """Link to one object. Machines open the separate detail panel (server-side selection, no JS)."""
    if section=="machines":
        return f'/machines?m={quote(str(key),safe="/")}#szczegoly'
    return f'/{section}#{section}-{key}'


def cell_meter(label,value,cached=False):
    """Compact table cell: number over a 3 px bar. Missing data is a dash over a dotted track, never 0%."""
    if value is None:
        return f'<span class="tm none" title="{e(label)}: brak danych"><span class="mv">—</span><span class="track"></span></span>'
    value=max(0.0,min(100.0,value))
    level=capped(value,cached)
    title=f"{label} {value:.1f}%"+(" (Proxmox, z cache gościa)" if cached else "")
    return (f'<span class="tm lv-{level}" title="{e(title)}"><span class="mv lv-{level}">{value:.0f}%{"*" if cached else ""}</span>'
            f'<span class="track"><i class="lv-{level}" style="--w:{value/100:.2f}"></i></span></span>')


NOT_APPLICABLE='<span class="na" title="nie dotyczy">n/d</span>'


def machine_row(item,selected):
    sub=e(item.note) if item.note else short_reason(item.reason)
    cpu,ram,disk=item.values
    sel=selected==item.key
    current=' aria-current="true"' if sel else ""
    cells=([NOT_APPLICABLE,NOT_APPLICABLE,cell_meter("Zajęte",disk)] if item.storage else
           [cell_meter("CPU",cpu),cell_meter("RAM",ram,item.ram_cached),cell_meter("Dysk",disk)])
    labels=("CPU","RAM*" if item.ram_cached else "RAM","Zajęte" if item.storage else "Dysk")
    return (f'<tr class="mr {norm(item.state)}{" sel" if sel else ""}" id="machines-{e(item.key)}">'
            f'<th scope="row" class="mn"><span class="mnw">{icon(KIND_ICON.get(item.kind,"host"),norm(item.state),small=True)}<span><a href="{e(item_href("machines",item.key))}"{current}>{e(item.name)}</a>'
            f'<span class="sub"><span class="kt">{e(item.kind)} · </span>{sub}</span></span></span></th>'
            f'<td class="mk">{e(item.kind)}</td>'
            f'<td class="ms">{badge(item.state)}{state(item.state)}</td>'
            +"".join(f'<td data-l="{e(l)}">{c}</td>' for l,c in zip(labels,cells))
            +f'<td class="h24">{item.spark}{item.strip}</td></tr>')


WATCH_QUIET=("OK","EXPECTED_OFFLINE","MAINTENANCE")


def machine_filter(items):
    """'Wszystkie / Do obserwacji': two radio inputs + :has() in CSS. Purely a view toggle: no form, no URL change, no script.
    Browsers without :has() never show the control (the rule is inside @supports) and keep the full list."""
    watched=sum(1 for i in items if i.state not in WATCH_QUIET)
    bar=('<div class="filter" role="group" aria-label="Filtr listy maszyn">'
         f'<input class="sr" type="radio" name="mf" id="f-all" checked><label for="f-all">Wszystkie <b>{len(items)}</b></label>'
         f'<input class="sr" type="radio" name="mf" id="f-warn"><label for="f-warn">Do obserwacji <b>{watched}</b></label></div>')
    none=('<section class="card fempty"><p class="empty">Brak maszyn do obserwacji: wszystkie są sprawne lub w stanie zamierzonym.</p></section>'
          if not watched else "")
    return bar,none


def machine_table(items,selected):
    head=('<thead><tr><th scope="col">Nazwa</th><th scope="col">Typ</th><th scope="col">Stan</th>'
          '<th scope="col" class="num">CPU</th><th scope="col" class="num">RAM</th><th scope="col" class="num">Dysk</th>'
          '<th scope="col">Historia 24 h</th></tr></thead>')
    body="".join(machine_row(i,selected) for i in items)
    cached=any(i.ram_cached for i in items)
    fallback=any(i.ram_fallback for i in items)
    bar,none=machine_filter(items)
    return (f'<div class="wrap">{bar}<section class="card" aria-label="Lista maszyn"><table class="mtab"><caption class="sr">Maszyny: stan, zajęcie zasobów i historia 24 h</caption>'
            f'{head}<tbody>{body}</tbody></table></section>{none}</div>'
            +('<p class="note">* RAM VM z Proxmox obejmuje cache gościa; sam RAM daje najwyżej stan obserwacji.</p>' if cached else "")
            +('<p class="note">Gdy brak świeżego pomiaru z gościa (Sentinel), kolumna RAM pokazuje wartość Proxmox zastępczo — '
              'nie jest to potwierdzona presja pamięci gościa.</p>' if fallback else ""))


def resource_track(label,value,level,cached):
    title=f"{label} {value:.1f}%"+(" (Proxmox, z cache gościa)" if cached else "")
    return (f'<span class="track" role="img" aria-label="{e(title)}; progi {USAGE_WARNING:.0f}% i {USAGE_CRITICAL:.0f}%" title="{e(title)}">'
            f'<i class="lv-{level}" style="--w:{max(0.0,min(100.0,value))/100:.2f}"></i></span>')


def detail_resources(store,machine,now):
    """ONE "Zasoby" block: per resource label, value, meter (80/90 ticks), trend text, absolute figures, source notes only
    for non-default RAM sources, and a 24 h sparkline at or above the watch threshold. Thresholds once, under the block."""
    m=machine["display_metrics"]
    cpu,_,disk=usage(m)
    mv=ram_view(machine)
    disk_abs=f'{size(m.get("filesystem_used_bytes"))} z {size(m.get("filesystem_capacity_bytes"))}'
    ram_abs,ram_notes=ram_lines(mv,m,machine["kind"])
    if machine["kind"]=="storage":
        wanted=(("Zajęte","disk",disk,False,disk_abs,[]),)
    else:
        wanted=(("CPU","cpu",cpu,False,None,[]),(mv.label,"guest_ram" if mv.source=="guest" else "ram",mv.ram,mv.capped,ram_abs,ram_notes),
                ("Dysk" if machine["kind"] in ("qemu","lxc","node") else "Storage","disk",disk,False,disk_abs,[]))
    cards=[]
    for label,column,value,cached,absolute,notes in wanted:
        if value is None:
            cards.append(f'<div class="rc none"><div class="rt"><span class="lbl">{e(label)}</span><b class="mv">—</b></div>'
                         f'<span class="track" role="img" aria-label="{e(label)}: brak danych"></span><span class="sub">Brak danych</span></div>')
            continue
        if column=="guest_ram":
            history=[(h["observed_at"],h["ram"]) for h in store.object_history("guest_memory",now-DAY,machine["object_id"])]
        else:
            history=[(h["observed_at"],h[column]) for h in store.object_history("machines",now-DAY,machine["object_id"])]
        level=capped(value,cached)
        svg,trend=sparkline(history,now,level,label,machine["name"])
        body=f'<span class="sub">{e(trend)}</span>'
        if absolute:
            body+=f'<span class="sub ab">{e(absolute)}</span>'
        if notes:
            body+='<dl class="rn2">'+"".join(f'<dt>{e(k)}</dt><dd>{v}</dd>' for k,v in notes)+'</dl>'
        if value>=USAGE_WARNING and not trend.startswith("Za mało danych"):
            body+=f'<div class="dsp"><div class="dsl"><b>{e(label)}</b> · ostatnie 24 h</div>{svg}</div>'
        cards.append(f'<div class="rc lv-{level}"><div class="rt"><span class="lbl">{e(label)}{"*" if cached else ""}</span>'
                     f'<b class="mv lv-{level}">{value:.0f}%</b></div>{resource_track(label,value,level,cached)}{body}</div>')
    return (f'<div class="res" role="group" aria-label="Zasoby">{"".join(cards)}'
            f'<p class="th">Progi: obserwacja od {USAGE_WARNING:.0f}%, krytyczny od {USAGE_CRITICAL:.0f}%.</p></div>')


def machine_detail(item,now,sparks=""):
    """Separate panel for the selected machine: details, meters and the policy form."""
    sub=e(item.note) if item.note else short_reason(item.reason)
    details=''.join(f'<dt>{e(k)}</dt><dd>{v}</dd>' for k,v in item.details)
    level=norm(item.state)
    pill_kind=level if level in PILL_KINDS else "DISABLED"
    return (f'<section class="card mdet {level}" id="szczegoly" aria-labelledby="mdet-h">'
            f'<div class="dh">{icon(KIND_ICON.get(item.kind,"host"),level)}<span class="nb2"><h2 id="mdet-h">{e(item.name)}</h2>'
            f'<span class="hp">{badge(item.state)}{pill(pill_kind,LABELS.get(item.state,item.state))}'
            f'<span class="sub">{e(item.kind)} · {sub} · odczyt {ago(item.observed_at,now)}</span></span></span>'
            f'<a class="close" href="{e(row_href(item.key))}">Zamknij</a></div>'
            f'<div class="db"><div class="dm"><h3 class="rh">Zasoby</h3>{sparks}'
            f'<div class="mf">Ostatnie 24 h {item.strip}</div></div>'
            f'<div><dl class="idl">{details}</dl>{item.form}</div></div></section>')


def row_href(key):
    """Anchor of one machine row in the machines table (highlighted with :target)."""
    return f'/machines#machines-{quote(str(key),safe="/")}'


def worst_metric(r):
    """(label, value, cached) of the highest resource reading at or above the watch threshold, or None."""
    cpu,_,disk=usage(r["display_metrics"])
    mv=ram_view(r)
    names=(("Zajęte",disk,False),) if r["kind"]=="storage" else (("CPU",cpu,False),(mv.label,mv.ram,mv.capped),("Dysk",disk,False))
    hits=[(value,label,cached) for label,value,cached in names if value is not None and value>=USAGE_WARNING]
    if not hits:return None
    value,label,cached=max(hits)
    return label,value,cached


def flag_text(name,metric,state):
    if metric is None:
        return f"{name} · {LABELS.get(state,state)}"
    label,value,_=metric
    if label=="RAM z cache":
        return f"{name} · RAM {value:.0f}% (z cache)"
    return f"{name} · {label.lower() if label in ('Dysk','Zajęte') else label} {value:.0f}%"


def hero_flags(items,machines_by_id,limit=8):
    """One link per machine that is WARNING/CRITICAL now, from the already computed state (no forecast)."""
    hot=[i for i in items if i.state in ("WARNING","CRITICAL")]
    if not hot:return ""
    out=[]
    for i in hot[:limit]:
        r=machines_by_id.get(i.object_id)
        text=flag_text(i.name,worst_metric(r) if r else None,i.state)
        out.append(f'<a class="flag {norm(i.state)}" href="{e(row_href(i.key))}" aria-label="{e(text)}, {e(LABELS[norm(i.state)])}">'
                   f'<i aria-hidden="true">{SYMBOLS[norm(i.state)]}</i>{e(text)}</a>')
    if len(hot)>limit:
        out.append(f'<a class="flag more" href="/machines">+{len(hot)-limit} więcej</a>')
    return f'<div class="flags" role="group" aria-label="Maszyny do obserwacji">{"".join(out)}</div>'


def machine_list(items):
    """Dashboard list of every machine: state, current CPU (or storage use) and its 24 h sparkline."""
    rows=[]
    for i in items:
        cpu,_,disk=i.values
        value=disk if i.storage else cpu
        shown=f"{value:.0f}%" if value is not None else "—"
        sub=e(i.note) if i.note else short_reason(i.reason)
        rows.append(f'<a class="line ml {norm(i.state)}" href="{e(item_href("machines",i.key))}">{badge(i.state)}<span class="nb"><span class="name">{e(i.name)}</span>'
                    f'<span class="sub">{e(i.kind)} · {sub}</span></span>{i.spark}'
                    f'<span class="mv"><small>{"zajęte" if i.storage else "CPU"}</small>{shown}</span></a>')
    return card('<div class="list">'+"".join(rows)+'</div>',css=" span",cap="Maszyny",count=len(items))


def attention(items,now,skip_usage_warnings=False):
    """Problems grouped by section, state and reason: '3 objects waiting for policy' is one row."""
    groups={}
    for item in items:
        if item.state in QUIET or item.informational:continue
        if skip_usage_warnings and item.reason=="usage_high":continue
        groups.setdefault((item.section,item.state,item.reason),[]).append(item)
    ordered=sorted(groups.items(),key=lambda g:(severity(g[0][1]),-len(g[1]),SOURCES.index(g[0][0]) if g[0][0] in SOURCES else 9))
    out=[]
    for (section,st,why),members in ordered:
        label=dict(SECTIONS)[section]
        seen=oldest(m.observed_at for m in members)
        if len(members)==1:
            m=members[0]
            sub=e(m.note) if m.note else short_reason(why)
            out.append(f'<a class="line {norm(st)}" href="{e(item_href(section,m.key))}">{badge(st)}<span class="nb"><span class="name">{e(m.name)}</span>'
                       f'<span class="sub">{e(label)} · {sub}</span></span>{ago(seen,now)}</a>')
            continue
        noun=plural(len(members),"obiekt","obiekty","obiektów")
        names=''.join(f'<li><a href="{e(item_href(section,m.key))}">{e(m.name)}</a></li>' for m in members)
        out.append(f'<details class="row group {norm(st)}"><summary>{badge(st)}<span class="nb"><span class="name">{e(label)}: {len(members)} {noun}</span>'
                   f'<span class="sub">{short_reason(why)}</span></span>{ago(seen,now)}</summary>'
                   f'<div class="more"><p>{reason(why)}</p><ul class="names">{names}</ul></div></details>')
    return out


DISABLED_REASONS=("backup_disabled","automation_disabled")


def is_disabled(item):
    return item.state=="EXPECTED_OFFLINE" and item.reason in DISABLED_REASONS


def disabled_count(items):
    return sum(1 for i in items if not i.informational and is_disabled(i))


def counts_of(items):
    """Bucket counts of monitored objects. A deliberately disabled backup/automation plan
    has nothing to succeed at, so it is neither a success nor part of the total."""
    counts={}
    for i in items:
        if i.informational or is_disabled(i):continue
        k=bucket(i.state)
        counts[k]=counts.get(k,0)+1
    return counts


KPI_WORDS={"machines":"sprawnych","backups":"w terminie","services":"odpowiada","automation":"wykonanych","sentinel":"online"}


PILL_LABEL={"OK":"Sprawny","WARNING":"Ostrzeżenie","CRITICAL":"Krytyczny","UNKNOWN":"Brak danych","STALE":"Brak danych"}


def kpi(section,items,configured,strip_html,link=True,title=False):
    label=dict(SECTIONS)[section]
    tag,href=("a",f' href="/{section}"') if link else ("div","")
    # On a section's own page the label is the page title (h1), not a repeated small caption.
    name=f'<h1 class="ph">{e(label)}</h1>' if title else f'<span class="kn">{e(label)}</span>'
    if not configured:
        return (f'<{tag} class="kpi"{href}>{icon(section,"UNKNOWN")}<span class="kl">{name}'
                f'<span class="big UNKNOWN">—<small>źródło nieskonfigurowane</small></span></span>'
                f'{pill("GAP","BRAK ŹRÓDŁA","Luka monitoringu: źródło nieskonfigurowane, brak odczytu")}<span class="fn">brak odczytu</span></{tag}>')
    counts=counts_of(items)
    total=sum(counts.values())
    values=[i.state for i in items if not i.informational]
    level=norm(summary_state(values)) if values else "UNKNOWN"
    ok=counts.get("OK",0)
    word=KPI_WORDS[section] if ok==total else f"z {total} {KPI_WORDS[section]}"
    off=disabled_count(items)
    if not total:
        number,word="—",(f"wyłączone: {off}" if off else "brak obiektów")
        status=pill("DISABLED","Wyłączone") if off else pill("UNKNOWN",PILL_LABEL["UNKNOWN"])
        level="UNKNOWN"
    else:
        number=str(ok)
        if off:word+=f" · wyłączone: {off}"
        status=pill(level,PILL_LABEL[level])
    seen=oldest(i.observed_at for i in items if not i.informational)
    foot=f'<span class="fn">odczyt {e(hhmm(seen))}</span>' if seen is not None else ""
    return (f'<{tag} class="kpi"{href}>{icon(section,level)}<span class="kl">{name}'
            f'<span class="big {level if level!="OK" else ""}">{e(number)}<small>{e(word)}</small></span></span>{status}{strip_html}{foot}</{tag}>')


def watch_cards(items,machines_by_id,store,now,covered=None):
    """One card per resource at or above 80 %: value, 24 h sparkline, thresholds.
    covered (a set) receives (object_id, label) of every resource that got a card."""
    cards=[]
    rows=[]
    for item in items:
        r=machines_by_id.get(item.object_id)
        if r is None or item.state not in ("WARNING","CRITICAL") or item.reason not in ("usage_high","usage_critical"):continue
        cpu,_,disk=usage(r["display_metrics"])
        mv=ram_view(r)
        ram,cached=mv.ram,mv.capped
        storage=r["kind"]=="storage"
        for label,column,value,c in ((("Zajęte","disk",disk,False),) if storage else
                                     (("CPU","cpu",cpu,False),(mv.label,"guest_ram" if mv.source=="guest" else "ram",ram,cached),("Dysk","disk",disk,False))):
            if value is not None and value>=USAGE_WARNING:
                rows.append((value,item,label,column,c))
    rows.sort(key=lambda x:-x[0])
    for value,item,label,column,cached in rows:
        if covered is not None:covered.add((item.object_id,label))
        level=capped(value,cached)
        if column=="guest_ram":
            history=[(h["observed_at"],h["ram"]) for h in store.object_history("guest_memory",now-DAY,item.object_id)]
        else:
            history=[(h["observed_at"],h[column]) for h in store.object_history("machines",now-DAY,item.object_id)]
        svg,trend=sparkline(history,now,level,label,item.name)
        threshold=USAGE_CRITICAL if level=="CRITICAL" else USAGE_WARNING
        if cached and column=="ram" and label=="RAM z cache":
            trend+=" · z cache gościa, maks. obserwacja"
        elif cached and column=="ram":
            trend+=" · brak świeżych danych z gościa, maks. obserwacja"
        elif column=="guest_ram":
            trend+=" · pomiar z gościa (Sentinel)"
        meta=f'odczyt {hhmm(r["observed_at"])} · próg {threshold:.0f}%'
        cards.append(f'<section class="card {level}"><div class="wh"><div class="wl">{pill(level,"KRYTYCZNE" if level=="CRITICAL" else "DO OBSERWACJI")}'
                     f'<a class="wt" href="{e(item_href("machines",item.key))}" style="color:inherit" title="{e(item.name)} · {e(label)}">{e(item.name)} · {e(label)}</a>'
                     f'<span class="ws">{e(meta)}</span><span class="ws wd" title="{e(trend)}">{e(trend)}</span></div><span class="wv">{value:.0f}%</span></div>'
                     f'<div class="spark">{svg}</div><div class="axis" aria-hidden="true"><span>-24h</span><span>-12h</span><span>teraz</span></div></section>')
    return cards


def top_usage(machines,limit=4,covered=frozenset()):
    """Highest readings not already shown as a watch card (no repetition on the dashboard)."""
    entries=[]
    for r in machines:
        cpu,_,disk=usage(r["display_metrics"])
        mv=ram_view(r)
        ram,cached,ram_label=mv.ram,mv.capped,mv.label
        if r["kind"]=="storage":
            entries.append((disk,r["name"],"zajęte",False,"Zajęte",r["object_id"]))
        else:
            entries+=[(cpu,r["name"],"CPU",False,"CPU",r["object_id"]),(ram,r["name"],ram_label,cached,ram_label,r["object_id"]),
                      (disk,r["name"],"dysk",False,"Dysk",r["object_id"])]
    entries=sorted((x for x in entries if x[0] is not None and (x[5],x[4]) not in covered),key=lambda x:-x[0])[:limit]
    if not entries:
        return ""
    out=[]
    for value,name,label,cached,_,_ in entries:
        level=capped(value,cached)
        out.append(f'<div class="use lv-{level}"><div class="ut"><span class="un">{e(name)} <span>· {e(label)}</span></span>'
                   f'<span class="uv">{value:.0f}%</span></div><div class="track"><i style="--w:{max(0,min(100,value))/100:.2f}"></i></div></div>')
    return "".join(out)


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
        return '<p class="empty">Brak znanych luk monitoringu.</p>'
    return '<div class="list">'+''.join(
        f'<details class="row gap"><summary>{gap_badge()}<span class="nb"><span class="name">{e(name)}</span>'
        f'<span class="sub">{e(why)}</span></span><span class="age"></span></summary>'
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


LOGO=('<svg width="26" height="26" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2.5l8.2 4.75v9.5L12 21.5l-8.2-4.75v-9.5z" fill="none" '
      'stroke="#eceff3" stroke-width="1.6" stroke-linejoin="round"></path><path d="M8 12h2.2l1.3-3 2 6 1.3-3H16" fill="none" stroke="#3ecf8e" '
      'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"></path></svg>')
MENU_ICON=('<svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h10" stroke="currentColor" '
           'stroke-width="1.8" stroke-linecap="round"></path></svg>')


def hhmm(value):
    try:
        return datetime.fromtimestamp(value,ZoneInfo("Europe/London")).strftime("%H:%M")
    except (TypeError,ValueError,OSError,OverflowError):
        return "—"


def dashboard(scheduler,by_section,configured,machines,machines_hist,backups,active,now):
    settings=scheduler.settings
    monitored=[i for k in SOURCES if configured[k] for i in by_section[k] if not i.informational]
    counts=counts_of(monitored)
    total=sum(counts.values())
    crit,warn,unk=counts.get("CRITICAL",0),counts.get("WARNING",0),counts.get("UNKNOWN",0)
    if not total:
        level,headline="UNKNOWN","Brak danych"
    elif crit:
        level,headline="CRITICAL",f'{crit} {plural(crit,"problem","problemy","problemów")}'
    elif warn:
        level,headline="WARNING",f"{warn} do obserwacji"
    elif unk:
        level,headline="UNKNOWN",f"{unk} bez danych"
    else:
        level,headline="OK","Wszystko działa"
    sub=[]
    if crit and warn:sub.append(f"{warn} do obserwacji")
    if unk and level!="UNKNOWN":sub.append(f"{unk} bez danych")
    seen=oldest(i.observed_at for i in monitored)
    sub.append(f'<span title="najstarszy odczyt: {e(when(seen))}">odczyt {e(hhmm(seen))}</span>' if seen else "brak odczytu")
    healthy=scheduler.healthy()
    live=('<span class="live"><i></i>NA ŻYWO</span>' if healthy else
          '<span class="live off" title="Harmonogram BMS nie zapisuje odczytów"><i></i>BEZ ODCZYTU NA ŻYWO</span>')
    hero=(f'<section class="card hero span" aria-label="Stan ogólny: {e(LABELS[level] if level in LABELS else level)}"><i class="acc {level}" aria-hidden="true"></i>{ring(counts,total)}'
          f'<div class="hx">{live}<h1 class="{level}">{e(headline)}</h1><span class="sub">{" · ".join(sub)}</span>'
          f'{hero_flags(by_section["machines"],{r["object_id"]:r for r in machines})}</div></section>')
    out=[hero]
    problems=attention(monitored,now,skip_usage_warnings=True)
    if problems:
        out.append(card('<div class="list">'+"".join(problems)+'</div>',css=" span",cap="Wymagają uwagi",count=len(problems)))
    if active:
        out.append(card(row_list(event_items(active),now),css=" span CRITICAL",cap="Aktywne incydenty",count=len(active)))
    rows="".join(kpi(k,by_section[k],configured[k],strip(hourly(section_history(scheduler,k,machines_hist,now),now),dict(SECTIONS)[k],now))
                 for k in ("machines","backups","services","automation"))
    out.append(f'<section class="card sumrow span" aria-label="Podsumowanie źródeł">{rows}</section>')
    machines_by_id={r["object_id"]:r for r in machines}
    covered=set()
    wcards=watch_cards(by_section["machines"],machines_by_id,scheduler.store,now,covered)
    tiles=list(wcards)
    if configured["machines"]:
        usage_rows=top_usage(machines,covered=covered)
        if usage_rows:
            tiles.append(card(usage_rows,cap="Pozostałe największe zajęcie" if covered else "Największe zajęcie"))
        elif not covered:
            tiles.append(card('<p class="empty">Brak odczytów zajęcia zasobów.</p>',cap="Największe zajęcie"))
    if wcards:
        hosts=len({o for o,_ in covered})
        n=len(wcards)
        out.append('<div class="watchbox span"><h2 class="wcap">Zajęcie zasobów od 80%'
                   f'<span class="c">{n} {plural(n,"odczyt","odczyty","odczytów")} · {hosts} {plural(hosts,"obiekt","obiekty","obiektów")}</span></h2>'
                   '<p class="wnote">Karta to jeden zasób (CPU, RAM lub dysk). Licznik stanu ogólnego liczy obiekty, więc jeden obiekt może mieć kilka kart.</p>'
                   '<div class="watch">'+"".join(tiles)+'</div></div>')
    else:
        out+=tiles
    if configured["machines"] and by_section["machines"]:
        out.append(machine_list(by_section["machines"]))
    gaps=monitoring_gaps(settings,configured,backups,get_automation(scheduler,now))
    if gaps:
        n=len(gaps)
        out.append(f'<a class="gaps span" href="/settings#luki"><span>{n} {plural(n,"luka","luki","luk")} monitoringu</span><span class="go">Pokaż →</span></a>')
    else:
        out.append('<p class="gaps span">Brak znanych luk monitoringu</p>')
    out.append('<p class="note span">Kontrole z perspektywy BMS, nie internetu. Brak danych nigdy nie jest liczony jako sprawność. '
               f'Progi zajęcia: obserwacja od {USAGE_WARNING:.0f}%, krytyczny od {USAGE_CRITICAL:.0f}%.</p>')
    return '<div class="dash">'+"".join(out)+'</div>'


def section_head(section,items,configured,strip_html=""):
    """Top card of a list section: page title, count and 24 h strip. Lists below are sorted problems
    first, so a separate 'needs attention' card would only repeat them (the dashboard keeps it)."""
    return f'<section class="card">{kpi(section,items,configured,strip_html,link=False,title=True)}</section>'


def fleet_notice(scheduler,now):
    """Explicit banner when the fleet-health source cannot deliver a usable snapshot (never shown as OK)."""
    cfg=scheduler.settings.sentinel
    try:
        cur=scheduler.store.current(cfg.source_id,now=now)
    except KeyError:
        return ""
    if cur["state"]==State.OK.value:
        return ""
    why=cur["reason"]
    text=("Hub nie udostępnia listy agentów (np. /api/hosts zwraca 404 po wdrożeniu Sentinel BS PR #13). Stan floty: NIEZNANY. "
          "Wymagany osobny, autoryzowany kontrakt tylko do odczytu." if why=="sentinel_inventory_unavailable"
          else f"Brak aktualnego odczytu floty (powód: {REASONS.get(why,why)}). Stan floty: NIEZNANY, nie OK.")
    return f'<section class="card UNKNOWN"><p class="empty" role="status">{e(text)}</p></section>'


def outbox_problems(scheduler):
    """Read-only counts of terminal/undecided outbox rows. None = unknown (never 0 on read failure)."""
    from .delivery import Outbox
    try:
        status=Outbox(scheduler.store,scheduler.incident_policies).channel_status()
    except sqlite3.Error:
        return {"FAILED":None,"UNCERTAIN":None}
    return {"FAILED":status.get("FAILED",0),"UNCERTAIN":status.get("UNCERTAIN",0)}


OUTBOX_CLASS={"FAILED":"błąd wysyłki (przyczyna nie jest zapisywana)","UNCERTAIN":"wynik wysyłki nieznany"}


def outbox_recent(scheduler,limit=20):
    """Newest FAILED/UNCERTAIN outbox rows: time, channel, check, event, reason class. No bodies, no secrets.
    None = unknown (read failure). Telegram is the only outbox channel."""
    try:
        with scheduler.store.connection() as db:
            rows=db.execute("SELECT o.created_at,o.state,o.event,o.attempts,i.check_id FROM notification_outbox o "
                            "JOIN incidents i ON i.id=o.incident_id WHERE o.state IN ('FAILED','UNCERTAIN') "
                            "ORDER BY o.created_at DESC,o.id DESC LIMIT ?",(limit,)).fetchall()
    except sqlite3.Error:
        return None
    return [dict(zip(("created_at","state","event","attempts","check_id"),r)) for r in rows]


def outbox_section(rows):
    if rows is None:return '<section class="card" id="outbox-lista"><p class="note">Lista nieudanych powiadomień: brak danych.</p></section>'
    if not rows:return ""
    items="".join(f'<li>{e(when(r["created_at"]))} · Telegram · {e(r["check_id"])} · {e(r["event"])} — '
                  f'{e(OUTBOX_CLASS.get(r["state"],r["state"]))}, prób: {int(r["attempts"])}</li>' for r in rows)
    return ('<section class="card" id="outbox-lista"><h2 class="cap">Nieudane i niepewne powiadomienia</h2>'
            '<p class="note">Najwyżej 20 ostatnich, bez treści wiadomości. Tylko odczyt, bez ponawiania.</p>'
            f'<ul class="note">{items}</ul></section>')


def page(scheduler,section,csrf,channels,selected=None):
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
    machines_hist=machine_history(scheduler.store,machines,now,scheduler.settings.guest_telemetry.guest_memory_max_age if scheduler.settings.guest_telemetry else 180) if section in ("dashboard","machines") else {}
    sect_strip=lambda key:strip(hourly(section_history(scheduler,key,machines_hist,now),now),dict(SECTIONS)[key],now)
    if section in ("dashboard","machines"):
        attach_sparks(by_section["machines"],machines,metric_history(scheduler.store,machines,now),now)
    if section=="dashboard":
        content=dashboard(scheduler,by_section,configured,machines,machines_hist,backups,active,now)
    elif section=="machines":
        items=by_section["machines"]
        for item in items:
            item.strip=strip(hourly(machines_hist.get(item.object_id,[]),now),f"{item.name}",now,small=True)
        content=section_head("machines",items,configured["machines"],sect_strip("machines"))
        if not items:
            content+=card(f'<p class="empty">{"Brak danych z Proxmox." if configured["machines"] else "Źródło Proxmox nie jest skonfigurowane."}</p>')
        else:
            chosen=next((i for i in items if i.key==selected),None) if selected else None
            if chosen:
                by_id={r["object_id"]:r for r in machines}
                content+=machine_detail(chosen,now,detail_resources(scheduler.store,by_id[chosen.object_id],now) if chosen.object_id in by_id else "")
            elif selected:
                content+='<p class="note" id="szczegoly">Nie znaleziono wybranej maszyny. Wybierz ją z listy.</p>'
            content+=machine_table(items,chosen.key if chosen else None)
        content+=('<p class="note">Wybierz maszynę, aby zobaczyć szczegóły i politykę oczekiwanego stanu. Dla VM dysk to główny system plików (/), '
                  'gdy agent gościa go raportuje. „—” to brak danych, nie 0%; „n/d” — nie dotyczy. Historia 24 h: wykres to CPU (dla storage: zajęte), pasek poniżej to jedna kreska na godzinę, szara = brak próbek.</p>')
    elif section=="backups":
        items=by_section["backups"]
        content=section_head("backups",items,configured["backups"],sect_strip("backups"))
        content+=card(row_list(items,now,"Brak danych o kopiach." if configured["backups"] else "Odczyt kopii zapasowych nie jest skonfigurowany."),cap="Plany kopii",count=len(items))
        uncovered=missing_backup_plans(machines,backups) if configured["backups"] and backups else []
        if uncovered:
            names=", ".join(f'{r["name"]} ({r["object_id"].rsplit("/",1)[-1]})' for r in uncovered)
            content+=f'<p class="note">Maszyny z polityką „Uruchomiona” bez żadnego planu kopii w Proxmox: {e(names)}.</p>'
        content+='<p class="note">Obecność archiwum nie potwierdza możliwości odtworzenia.</p>'
    elif section=="services":
        items=by_section["services"]
        content=section_head("services",items,configured["services"],sect_strip("services"))
        if not items:
            content+=card('<p class="empty">Brak skonfigurowanych kontroli usług.</p>')
        groups={}
        for item in items:
            groups.setdefault(item.group,[]).append(item)
        ordered=sorted(groups.items(),key=lambda g:(severity(summary_state([i.state for i in g[1]])),g[0]))
        history={}
        for r in scheduler.store.check_history([i.key for i in items],now-DAY):
            history.setdefault(r["check_id"],[]).append((r["observed_at"],r["state"]))
        blocks=[]
        for server,members in ordered:
            level=norm(summary_state([i.state for i in members]))
            ok=sum(bucket(i.state)=="OK" for i in members)
            samples=[s for i in members for s in history.get(i.key,[])]
            # One compact list per server (full width): expanding a check never stretches a neighbour.
            blocks.append(f'<section class="card {level if level in ("WARNING","CRITICAL") else ""}" aria-label="Usługi {e(server)}"><div class="sh"><span class="sn"><h2 class="st">{e(server)}</h2>'
                          f'<span class="ss">{ok}/{len(members)} OK</span></span>{strip(hourly(samples,now),f"Usługi {server}",now,small=True)}</div>'
                          f'{row_list(members,now)}</section>')
        content+="".join(blocks)
    elif section=="sentinel":
        items=by_section["sentinel"]
        if not configured["sentinel"]:
            content=section_head("sentinel",items,False)+card('<p class="empty">Źródło Sentinel nie jest skonfigurowane (brak tokenu Hubu tylko do odczytu). Stan agentów: brak danych.</p>')
        else:
            content=section_head("sentinel",items,True,'<span class="strip"><span class="sc">BEZ HISTORII</span></span>')
            content+=fleet_notice(scheduler,now)
            content+=card(row_list(items,now,"Brak danych o agentach — to nie oznacza, że flota jest sprawna."),cap="Agenci",count=len(items))
    elif section=="automation":
        items=by_section["automation"]
        content=section_head("automation",items,configured["automation"],sect_strip("automation"))
        content+=card(row_list(items,now,"Brak danych o automatyzacjach." if configured["automation"] else "Odczyt automatyzacji nie jest skonfigurowany."),cap="Zadania",count=len(items))
        content+='<p class="note">Źródło: historia zadań vzdump w Proxmox (tylko odczyt). Inne automatyzacje (cron, timery systemd) nie mają zweryfikowanego źródła.</p>'
    elif section=="events":
        items=event_items(events)
        n=len(active)
        level=norm(summary_state([r["state"] for r in active])) if active else ""
        content=(f'<section class="card"><div class="kpi"><span class="kl"><h1 class="ph">Zdarzenia</h1>'
                 f'<span class="big {level}">{n}<small>{"aktywny" if n==1 else "aktywnych"} · {len(events)-n} zamkniętych</small></span></span></div></section>')
        content+=card(row_list([i for i in items if i.css!=" closed"],now,"Brak aktywnych incydentów."),cap="Aktywne",count=n)
        content+=card(row_list([i for i in items if i.css==" closed"],now,"Brak zamkniętych incydentów."),cap="Zamknięte",count=len(events)-n)
    else:
        channel_labels={"idle":"Brak oczekujących powiadomień","SENT":"Wysłano","RETRY":"Ponowienie","FAILED":"Błąd","UNCERTAIN":"Dostarczenie niepewne","credentials_unavailable":"Brak danych dostępu","sent":"Wysłano sygnał","failed":"Błąd wysyłki","scheduler_not_ready":"Scheduler niegotowy","worker_error":"Błąd kanału"}
        rows=[("Telegram",channel_labels.get(channels.get("telegram"),"Nie skonfigurowano" if settings.telegram is None else "Oczekuje")),
              ("Watchdog",channel_labels.get(channels.get("watchdog"),"Nie skonfigurowano" if settings.watchdog is None else "Oczekuje"))]
        sources=[(dict(SECTIONS)[k],"skonfigurowane" if configured[k] else "nieskonfigurowane") for k in SOURCES]
        thresholds=[("Obserwacja (bursztyn)",f"od {USAGE_WARNING:.0f}%"),("Krytyczny (czerwień)",f"od {USAGE_CRITICAL:.0f}%"),("Dotyczy","CPU, RAM, dysk, storage")]
        kv=lambda pairs:"".join(f'<div class="kv"><span>{e(k)}</span><span>{e(v)}</span></div>' for k,v in pairs)
        outbox=outbox_problems(scheduler)
        def outbox_row(label,n):
            if n is None:
                return f'<div class="kv"><span>{e(label)}</span><span>brak danych</span></div>'
            return f'<div class="kv"><span>{e(label)}</span><span class="{"WARNING ob" if n else "ob"}">{n}</span></div>'
        notify=(kv(rows)+outbox_row("Nieudane powiadomienia",outbox["FAILED"])+outbox_row("Dostarczenie niepewne",outbox["UNCERTAIN"])
                +'<p class="note" id="outbox">Nieudane: wysyłka zakończyła się błędem i nie będzie ponawiana. Niepewne: nie wiadomo, czy wiadomość dotarła. '
                'To tylko licznik. Stare alerty nie są wysyłane ponownie.</p>')
        gaps=monitoring_gaps(settings,configured,backups,get_automation(scheduler,now))
        from .panel_controls import render
        content=('<div class="cols">'+card(notify,cap="Powiadomienia")+card(kv(sources),cap="Źródła danych")+card(kv(thresholds),cap="Progi zajęcia zasobów")
                 +'</div>'+outbox_section(outbox_recent(scheduler))+f'<section class="card" id="luki"><h2 class="cap">Luki monitoringu<span class="c">{len(gaps)}</span></h2>{gap_list(gaps)}</section>'
                 +'<p class="note">Konfiguracja źródeł i sekretów jest przechowywana lokalnie. Politykę oczekiwanego stanu maszyny można zmienić w zakładce Maszyny, '
                 'o ile nie jest ustawiona w pliku konfiguracji.</p>')
        content+=render(scheduler,csrf,e,get_agents(scheduler,now))
    links=nav_links(section,counts)
    heading=f'<h1 class="ptitle">{e(title)}</h1>' if section=="settings" else ''
    return ('<!doctype html><html lang="pl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="color-scheme" content="dark"><title>{e(title)} · BMS</title><style>{CSS}</style></head><body>'
            f'<header class="top"><a class="brand" href="/" aria-label="BlackServ Monitoring — pulpit">{LOGO}<span class="bt"><b>BlackServ</b><small>Monitoring</small></span></a>'
            f'<nav class="deskn" aria-label="Nawigacja">{links}</nav>'
            f'<details class="menu"><summary aria-label="Menu: {e(title)}">{MENU_ICON}</summary><nav aria-label="Nawigacja mobilna">{links}</nav></details></header>'
            f'<main>{heading}{content}'
            '<footer>Tryb monitorowania: odczyt i powiadomienia. Bez automatycznych napraw.</footer></main></body></html>')


FONT_DIR=Path(__file__).resolve().parent/"static"/"fonts"
FONT_FILES=("inter-400.woff2","inter-500.woff2","inter-600.woff2","inter-700.woff2","jetbrains-mono-500.woff2","jetbrains-mono-600.woff2")
HEADERS={"Cache-Control":"no-store","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer"}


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
    fonts={name:(FONT_DIR/name).read_bytes() for name in FONT_FILES}
    @app.get("/static/fonts/{name}")
    async def font(name: str):
        # Public OFL font files only (exact allow-list); no operator data, so no authentication.
        if name not in fonts:return PlainTextResponse("Nie znaleziono.",status_code=404,headers=HEADERS)
        return Response(fonts[name],media_type="font/woff2",headers={"Cache-Control":"public, max-age=86400",
                        "X-Content-Type-Options":"nosniff","Cross-Origin-Resource-Policy":"same-origin"})
    @app.get("/")
    @app.get("/{section}")
    async def view(request: Request,section="dashboard"):
        if section not in dict(SECTIONS):return PlainTextResponse("Nie znaleziono.",status_code=404,headers=HEADERS)
        if not authorized(request,cfg):return denied()
        selected=request.query_params.get("m") if section=="machines" else None
        if selected is not None and not 0<len(selected)<=200:selected=None
        return HTMLResponse(page(scheduler,section,csrf,getattr(app.state,"channels",{}),selected),headers=HEADERS)
    async def operator_form(request, required, optional=()):
        if not authorized(request,cfg):
            return None,denied()
        origin=request.headers.get("origin")
        allowed={str(request.base_url).rstrip("/")} | ({cfg.public_origin} if cfg.public_origin else set())
        if origin is not None and origin not in allowed:
            return None,PlainTextResponse("Odmowa.",status_code=403,headers=HEADERS)
        if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
            return None,PlainTextResponse("Nieprawidłowe dane.",status_code=400,headers=HEADERS)
        buf=bytearray()
        async for chunk in request.stream():
            if len(buf)+len(chunk)>8192:
                return None,PlainTextResponse("Nieprawidłowe dane.",status_code=400,headers=HEADERS)
            buf.extend(chunk)
        try:
            form=parse_qs(buf.decode(),strict_parsing=True,keep_blank_values=True,max_num_fields=16)
            if not set(required)|{"csrf"} <= set(form) or set(form)-set(required)-set(optional)-{"csrf"} or any(len(v)!=1 for v in form.values()):
                raise ValueError("invalid form")
            form={k:v[0] for k,v in form.items()}
            if not hmac.compare_digest(form.pop("csrf").encode(),csrf.encode()):
                return None,PlainTextResponse("Odmowa.",status_code=403,headers=HEADERS)
            return form,None
        except (ValueError,UnicodeError):
            return None,PlainTextResponse("Nieprawidłowe dane.",status_code=400,headers=HEADERS)

    @app.post("/operator-policy")
    async def operator_policy(request: Request):
        from .panel_controls import update_policy
        form,error=await operator_form(request,("check_id","interval","failures","recoveries","dependencies","until"),("enabled",))
        if error: return error
        try:
            update_policy(scheduler,form)
        except (ValueError,KeyError,OverflowError,sqlite3.Error):
            return PlainTextResponse("Nieprawidłowe ustawienia kontroli.",status_code=400,headers=HEADERS)
        return RedirectResponse("/settings",status_code=303,headers=HEADERS)

    @app.post("/operator-retention")
    async def operator_retention(request: Request):
        from copy import deepcopy
        form,error=await operator_form(request,("days",))
        if error: return error
        try:
            data=deepcopy(scheduler.operator_settings)
            data["retention_days"]=int(form["days"])
            scheduler.apply_operator_settings(data,persist=True)
        except (ValueError,KeyError,sqlite3.Error):
            return PlainTextResponse("Nieprawidłowa retencja.",status_code=400,headers=HEADERS)
        return RedirectResponse("/settings",status_code=303,headers=HEADERS)

    @app.post("/operator-agent")
    async def operator_agent(request: Request):
        from .panel_controls import update_agent
        form,error=await operator_form(request,("host_id","state"))
        if error: return error
        try:
            update_agent(scheduler,form)
        except (ValueError,KeyError,sqlite3.Error):
            return PlainTextResponse("Nieprawidłowa polityka agenta.",status_code=400,headers=HEADERS)
        return RedirectResponse("/settings",status_code=303,headers=HEADERS)

    last_test=[0.0]
    @app.post("/operator-telegram-test")
    async def operator_telegram_test(request: Request):
        import asyncio
        import time
        from .runtime import read_secret
        from .delivery import send_telegram,format_test_message
        _,error=await operator_form(request,())
        if error: return error
        config=scheduler.settings.telegram
        if config is None:
            return PlainTextResponse("Telegram nie jest skonfigurowany.",status_code=409,headers=HEADERS)
        if time.monotonic()-last_test[0]<60:
            return PlainTextResponse("Odczekaj minutę przed kolejnym testem.",status_code=429,headers=HEADERS)
        last_test[0]=time.monotonic()
        try:
            token,chat=read_secret(config.token_file),read_secret(config.chat_id_file)
            result=await asyncio.to_thread(send_telegram,token,chat,format_test_message(),config.timeout)
        except (ValueError,OSError):
            return PlainTextResponse("Brak danych dostępu Telegram.",status_code=409,headers=HEADERS)
        return PlainTextResponse("Test wysłany." if result.status=="SENT" else "Nie potwierdzono wysyłki testu.",
                                 status_code=200 if result.status=="SENT" else 502,headers=HEADERS)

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
        return RedirectResponse(item_href("machines",key),status_code=303,headers=HEADERS)
