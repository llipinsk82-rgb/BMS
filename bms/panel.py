"""Authenticated, server-rendered Polish operator panel. No arbitrary target execution.

v0.3 "premium" layout: dark cards, a status ring, 24 h strips and sparklines drawn from stored
samples, server-rendered SVG only. No JavaScript: navigation and expansion use <details>. Missing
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
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, PlainTextResponse, Response
from .models import State, utc_now, validate_id
from .inventory import machine_state, usage, usage_state, usage_level, ram_includes_cache, USAGE_WARNING, USAGE_CRITICAL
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
CSS="""
@font-face{font-family:Inter;font-style:normal;font-weight:400;font-display:swap;src:url(/static/fonts/inter-400.woff2) format("woff2")}
@font-face{font-family:Inter;font-style:normal;font-weight:500;font-display:swap;src:url(/static/fonts/inter-500.woff2) format("woff2")}
@font-face{font-family:Inter;font-style:normal;font-weight:600;font-display:swap;src:url(/static/fonts/inter-600.woff2) format("woff2")}
@font-face{font-family:Inter;font-style:normal;font-weight:700;font-display:swap;src:url(/static/fonts/inter-700.woff2) format("woff2")}
@font-face{font-family:"JetBrains Mono";font-style:normal;font-weight:500;font-display:swap;src:url(/static/fonts/jetbrains-mono-500.woff2) format("woff2")}
@font-face{font-family:"JetBrains Mono";font-style:normal;font-weight:600;font-display:swap;src:url(/static/fonts/jetbrains-mono-600.woff2) format("woff2")}
:root{color-scheme:dark;--bg:#08090b;--card:#111419;--line:#1d232b;--text:#eceff3;--soft:#d6dbe2;--muted:#8a94a3;--dim:#6b7482;
--ok:#3ecf8e;--warn:#f5a524;--crit:#ff6b6b;--link:#9ec5ff;--track:#1a2028;--dash:#252c35;--unk:#5b6573;--nodata:#232a33;
--mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;font-feature-settings:"tnum" 1}
a{color:var(--link);text-decoration:none}a:hover{color:#c8ddff}
.mono{font-family:var(--mono)}
.top{display:flex;justify-content:space-between;align-items:center;padding:16px 20px;max-width:1100px;margin:0 auto}
.brand{display:flex;align-items:center;gap:10px;color:var(--text)}.brand:hover{color:var(--text)}
.brand .bt{display:flex;flex-direction:column;line-height:1.15}.brand b{font-weight:600;font-size:15px;letter-spacing:-.01em}
.brand small{font-size:11.5px;color:var(--muted)}
.menu{position:relative}
.menu>summary{list-style:none;cursor:pointer;width:44px;height:44px;display:flex;align-items:center;justify-content:center;background:var(--card);border:1px solid var(--line);border-radius:12px;color:var(--text)}
.menu>summary::-webkit-details-marker{display:none}.menu[open]>summary{border-color:#2c3540}
.menu nav{position:absolute;right:0;top:calc(100% + 8px);z-index:9;min-width:240px;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:6px;box-shadow:0 18px 40px #000c}
nav a{display:flex;justify-content:space-between;align-items:center;gap:12px;min-height:44px;padding:10px 12px;color:var(--soft);border-radius:10px}
nav a:hover{color:var(--text);background:#161a20}nav a[aria-current]{color:var(--text);background:#171c23;font-weight:600}
nav .n{font:600 12px/18px var(--mono);color:var(--bg);background:var(--unk);border-radius:9px;padding:0 7px}
nav .n.CRITICAL{background:var(--crit)}nav .n.WARNING{background:var(--warn)}
.deskn{display:none}
main{padding:4px 16px 24px;display:flex;flex-direction:column;gap:14px;max-width:1100px;margin:0 auto}
h1{margin:0;font-size:24px;font-weight:600;letter-spacing:-.02em;line-height:1.15}
.ptitle{padding:2px 4px 0}
p{margin:0}.muted{color:var(--muted)}.small{font-size:13px}.note{font-size:13px;color:var(--muted);padding:0 4px}
.card{background:var(--card);border:1px solid var(--line);border-radius:20px;overflow:hidden;min-width:0}
.card.WARNING{border-color:#3a2c12}.card.CRITICAL{border-color:#47201f}
.cap{margin:0;padding:14px 16px 8px;font-size:11.5px;color:var(--muted);letter-spacing:.06em;font-weight:600;text-transform:uppercase}
.cap .c{font-family:var(--mono);color:var(--dim);margin-left:6px}
.cap.WARNING{color:var(--warn)}.cap.CRITICAL{color:var(--crit)}
/* hero */
.hero{padding:20px;display:flex;align-items:center;gap:18px}
.hero svg{flex-shrink:0}.hero .hx{display:flex;flex-direction:column;gap:6px;min-width:0}
.live{display:inline-flex;align-items:center;gap:6px;font-size:11.5px;color:var(--ok);letter-spacing:.06em;font-weight:600}
.live i{width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 4px rgba(62,207,142,.15)}
.live.off{color:var(--muted)}.live.off i{background:transparent;border:1.5px dashed var(--muted);box-shadow:none}
.hero h1.CRITICAL{color:var(--crit)}.hero h1.WARNING{color:var(--warn)}.hero h1.UNKNOWN{color:var(--soft)}
.hero .sub{font-size:13px;color:var(--muted)}
/* KPI rows */
.kpi{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 16px;border-top:1px solid var(--line);color:var(--text)}
.kpi:first-child{border-top:0}a.kpi:hover{background:#13171d;color:var(--text)}
.kpi .kl{display:flex;flex-direction:column;gap:2px;min-width:0}
.kpi .kn{font-size:12px;color:var(--muted);letter-spacing:.02em}
.big{font-family:var(--mono);font-size:22px;font-weight:600;letter-spacing:-.02em;color:var(--text);line-height:1.3;white-space:nowrap}
.big small{font:500 13px Inter,system-ui,sans-serif;color:var(--muted);margin-left:6px;letter-spacing:0}
.big.WARNING{color:var(--warn)}.big.CRITICAL{color:var(--crit)}.big.UNKNOWN,.big.STALE{color:var(--muted)}
/* 24 h strip */
.strip{display:flex;flex-direction:column;align-items:flex-end;gap:4px;flex-shrink:0}
.bars{display:flex;gap:2px}.bars i{display:block;width:5px;height:16px;border-radius:1.5px;background:var(--nodata)}
.bars i.OK{background:var(--ok);opacity:.85}.bars i.WARNING{background:var(--warn)}.bars i.CRITICAL{background:var(--crit)}
.bars i.UNKNOWN{background:var(--unk)}
.strip .sc{font-size:10.5px;color:var(--dim);letter-spacing:.04em}
.strip.sm .bars i{width:4px;height:12px}
/* watch card */
.wh{padding:16px 16px 6px;display:flex;justify-content:space-between;align-items:flex-start;gap:12px}
.wh .wl{display:flex;flex-direction:column;gap:2px;min-width:0}
.wh .lab{font-size:11.5px;color:var(--warn);letter-spacing:.06em;font-weight:600}.CRITICAL .wh .lab{color:var(--crit)}
.wh .wt{font-size:16px;font-weight:600;overflow-wrap:anywhere}.wh .ws{font-size:12.5px;color:var(--muted)}
.wv{font-family:var(--mono);font-size:28px;font-weight:600;color:var(--warn);letter-spacing:-.02em;line-height:1.2}.CRITICAL .wv{color:var(--crit)}
.spark{padding:8px 16px 14px}.spark svg{display:block;max-width:100%;height:auto}
.axis{display:flex;justify-content:space-between;padding:0 16px 14px;font:11px var(--mono);color:var(--dim)}
/* usage rows */
.use{display:flex;flex-direction:column;gap:6px;padding:12px 16px;border-top:1px solid var(--line)}
.use .ut{display:flex;justify-content:space-between;gap:10px;font-size:13.5px}.use .un{color:var(--soft);overflow-wrap:anywhere}
.use .un span{color:var(--dim)}.use .uv{font-family:var(--mono);font-weight:600;color:var(--link)}
.track{height:4px;border-radius:2px;background:var(--track);overflow:hidden}.track i{display:block;height:100%;border-radius:2px;background:var(--link)}
.lv-WARNING .uv,.mv.lv-WARNING{color:var(--warn)}.lv-WARNING .track i,.track i.lv-WARNING{background:var(--warn)}
.lv-CRITICAL .uv,.mv.lv-CRITICAL{color:var(--crit)}.lv-CRITICAL .track i,.track i.lv-CRITICAL{background:var(--crit)}
/* gaps row */
.gaps{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:14px 16px;border:1px dashed var(--dash);border-radius:16px;color:var(--muted);font-size:13.5px;min-height:44px}
.gaps:hover{color:var(--soft)}.gaps .go{color:var(--link);white-space:nowrap}
/* status badge: symbol + aria-label, colour never alone */
.b{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:50%;font:700 12px/1 Inter,system-ui,sans-serif;flex:none;color:var(--bg)}
.b.OK{background:var(--ok)}.b.WARNING{background:var(--warn)}.b.CRITICAL{background:var(--crit)}
.b.UNKNOWN,.b.STALE{background:transparent;color:var(--muted);border:1.5px dashed var(--muted)}
.b.EXPECTED_OFFLINE,.b.MAINTENANCE{background:transparent;color:var(--dim);border:1.5px solid var(--dim)}
.b.GAP{background:transparent;color:var(--muted);border:1.5px dashed var(--dash);font-weight:600}
.state{font-weight:600}.state.OK{color:var(--ok)}.state.WARNING{color:var(--warn)}.state.CRITICAL{color:var(--crit)}
.state.UNKNOWN,.state.STALE,.state.MAINTENANCE,.state.EXPECTED_OFFLINE{color:var(--muted)}
/* list rows */
.row,.line{border-top:1px solid var(--line)}.list>:first-child{border-top:0}.cap+.list>:first-child{border-top:1px solid var(--line)}
a.line{color:var(--text)}a.line:hover{background:#13171d}
.row>summary,.line{display:grid;grid-template-columns:22px minmax(0,1fr) auto;column-gap:12px;align-items:center;padding:13px 16px;list-style:none;min-height:44px}
.row>summary{cursor:pointer}.row>summary::-webkit-details-marker{display:none}.row[open]>summary{background:#13171d}
.row.WARNING>summary,.line.WARNING{box-shadow:inset 3px 0 0 var(--warn)}.row.CRITICAL>summary,.line.CRITICAL{box-shadow:inset 3px 0 0 var(--crit)}
.name{display:block;font-weight:600;overflow-wrap:anywhere;line-height:1.3}
.sub{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px;color:var(--muted)}
.age{font:12px var(--mono);color:var(--dim);white-space:nowrap;text-align:right}
.more{padding:4px 16px 14px 50px;font-size:14px}
dl{display:grid;grid-template-columns:minmax(96px,max-content) minmax(0,1fr);gap:5px 14px;margin:6px 0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}
.group .names{margin:6px 0 0;padding-left:18px}
.closed .name,.info .name{color:var(--muted)}
.empty{padding:14px 16px;color:var(--muted);font-size:14px}
select,button{font:inherit;font-size:14px;background:#161a20;color:var(--text);border:1px solid var(--line);border-radius:10px;padding:9px 12px;min-height:40px;max-width:100%}
button{cursor:pointer;border-color:#2c3540}button:hover{border-color:var(--link)}
form{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
/* machine cards */
.mgrid{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
.mc{background:var(--card);border:1px solid var(--line);border-radius:16px;min-width:0}
.mc.WARNING{border-color:#3a2c12}.mc.CRITICAL{border-color:#47201f}.mc.UNKNOWN,.mc.STALE{border-style:dashed;border-color:#2a313b}
.mc>summary{list-style:none;cursor:pointer;display:flex;flex-direction:column;gap:12px;padding:14px 16px}
.mc>summary::-webkit-details-marker{display:none}.mc[open]>summary{border-bottom:1px solid var(--line)}
.mh{display:grid;grid-template-columns:22px minmax(0,1fr) auto;column-gap:12px;align-items:center}
.meters{display:flex;flex-direction:column;gap:7px}
.mt{display:grid;grid-template-columns:38px minmax(0,1fr) 44px;align-items:center;gap:10px;font-size:12px;color:var(--muted)}
.mt .track{height:4px}.mv{font:600 12.5px var(--mono);color:var(--soft);text-align:right}
.mt.none .mv{color:var(--dim);font-weight:500}.mt.none .track{background:repeating-linear-gradient(90deg,var(--track) 0 4px,transparent 4px 7px)}
.mf{display:flex;justify-content:space-between;align-items:flex-end;gap:10px;font-size:12px;color:var(--dim)}
.mc .more{padding:12px 16px 14px}
/* service chips */
.sh{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:14px 16px}
.sh .sn{display:flex;flex-direction:column;gap:2px;min-width:0}.sh .st{font-weight:600;font-size:16px;overflow-wrap:anywhere}
.sh .ss{font:12.5px var(--mono);color:var(--muted)}
.chips{display:flex;flex-wrap:wrap;gap:6px;padding:0 16px 14px}
.chip{display:inline-flex;align-items:center;gap:6px;min-height:30px;padding:4px 10px 4px 6px;border:1px solid var(--line);border-radius:999px;background:#0d1014;color:var(--soft);font-size:12.5px;max-width:100%}
.chip:hover{color:var(--text);border-color:#2c3540}.chip .b{width:18px;height:18px;font-size:10px}
.chip.WARNING{border-color:#3a2c12}.chip.CRITICAL{border-color:#47201f}.chip.UNKNOWN,.chip.STALE{border-style:dashed;border-color:#2a313b}
.chip span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fold{border-top:1px solid var(--line)}.fold>summary{cursor:pointer;padding:12px 16px;font-size:13px;color:var(--link);list-style:none;min-height:44px;display:flex;align-items:center}
.fold>summary::-webkit-details-marker{display:none}.fold>summary::after{content:"↓";margin-left:6px}.fold[open]>summary::after{content:"↑"}
.kv{display:flex;justify-content:space-between;gap:12px;padding:13px 16px;border-top:1px solid var(--line);font-size:14px}
.kv:first-child{border-top:0}.cap+.kv{border-top:1px solid var(--line)}.kv span:first-child{color:var(--muted)}.kv span:last-child{text-align:right}
footer{color:var(--dim);font-size:12px;padding:8px 4px 0}
.dash,.cols{display:flex;flex-direction:column;gap:14px}
@media(min-width:700px){.mgrid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:900px){
 .menu{display:none}.deskn{display:flex;gap:2px;flex-wrap:wrap;justify-content:flex-end}
 .deskn a{min-height:36px;padding:7px 11px;font-size:14px}
 main{padding:8px 20px 32px}
 .dash{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));align-items:start}.dash>.span{grid-column:1/-1}
 .mgrid{grid-template-columns:repeat(3,minmax(0,1fr))}
 .cols{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}
 .hero{padding:24px 28px;gap:28px}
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


def capped(value,cached=False):
    """Threshold level name of one value; cache-inclusive RAM never goes above WARNING."""
    level=usage_state(value)
    return ("WARNING" if cached and level==State.CRITICAL else level.value)


def meter(label,value,cached=False):
    """Label, 4 px bar and number. Missing data shows a dash over a dotted track, never an empty (0%) bar."""
    if value is None:
        return (f'<span class="mt none" title="{e(label)}: brak danych"><span>{e(label)}</span>'
                f'<span class="track"></span><span class="mv">—</span></span>')
    value=max(0.0,min(100.0,value))
    level=capped(value,cached)
    title=f"{label} {value:.1f}%"+(" (Proxmox, z cache gościa)" if cached else "")
    label=label+"*" if cached else label
    return (f'<span class="mt lv-{level}" title="{e(title)}"><span>{e(label)}</span>'
            f'<span class="track"><i class="lv-{level}" style="width:{value:.0f}%"></i></span><span class="mv lv-{level}">{value:.0f}%</span></span>')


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
        if fresh:
            # Resource thresholds: WARNING from 80 %, CRITICAL from 90 %. They never hide a CRITICAL
            # policy result and never turn missing data or an intended state into a problem-free one.
            level=usage_level(*usage(row["metrics"]),ram_cached=ram_includes_cache(row["kind"]))
            if level in (State.WARNING,State.CRITICAL) and (st==State.OK or (level==State.CRITICAL and st!=State.CRITICAL)):
                st,why=level,"usage_critical" if level==State.CRITICAL else "usage_high"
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


def usage_note(cpu,ram,disk,storage=False,ram_cached=False):
    """Worst resource at or above the warning threshold, as one short line."""
    names=(("Zajęte",disk,False),) if storage else (("CPU",cpu,False),("RAM z cache" if ram_cached else "RAM",ram,ram_cached),("Dysk",disk,False))
    hits=[(capped(value,cached)=="CRITICAL",value,label) for label,value,cached in names if value is not None and value>=USAGE_WARNING]
    if not hits:return None
    crit,value,label=max(hits)
    return f"{label} {value:.0f}% ≥ {USAGE_CRITICAL if crit else USAGE_WARNING:.0f}%"


def machine_group(r):
    if str(r["display_state"])=="EXPECTED_OFFLINE":return "offline"
    return {"node":"host","qemu":"vm","lxc":"ct","storage":"storage"}.get(r["kind"],"host")


def machine_items(machines,csrf):
    items=[]
    for r in machines:
        cpu,ram,disk=usage(r["display_metrics"])
        m=r["display_metrics"]
        cached=ram_includes_cache(r["kind"])
        guest=r["kind"] in ("qemu","lxc")
        storage=r["kind"]=="storage"
        details=[("Stan",state(r["display_state"])),("Powód",reason(r["display_reason"])),
                 ("Identyfikator",e(r["object_id"])),("Stan rzeczywisty",e(LABELS.get(r["actual_state"],r["actual_state"])))]
        if guest:
            source="konfiguracja" if r["policy_source"]=="config" else "panel"
            details.append(("Oczekiwany stan",f'{e(LABELS[r["expected_state"]])} <span class="muted">({source})</span>'))
        details+=[("CPU",e(f"{cpu:.1f}%" if cpu is not None else "—")),
                  ("RAM (Proxmox, z cache)" if cached else "RAM",e(f'{percent(m.get("memory_used_bytes"),m.get("memory_capacity_bytes"))} · {size(m.get("memory_used_bytes"))} z {size(m.get("memory_capacity_bytes"))}')
                   +(' <span class="muted">— obejmuje cache gościa; brak odczytu z gościa przez token tylko do odczytu, '
                     'więc sam RAM daje najwyżej stan obserwacji</span>' if cached else "")),
                  ("Dysk" if guest or r["kind"]=="node" else "Storage",
                   e(f'{percent(m.get("filesystem_used_bytes"),m.get("filesystem_capacity_bytes"))} · {size(m.get("filesystem_used_bytes"))} z {size(m.get("filesystem_capacity_bytes"))}')),
                  ("Progi",e(f"obserwacja od {USAGE_WARNING:.0f}%, krytyczny od {USAGE_CRITICAL:.0f}%")),
                  ("Czas działania",e(duration(m.get("uptime_seconds")))),("Odczyt",e(when(r["observed_at"])))]
        form=""
        if guest and r["policy_source"]=="config":
            form='<p class="muted small">Polityka ustawiona w konfiguracji BMS; zmiana tylko w pliku konfiguracji.</p>'
        elif guest:
            options=''.join(f'<option value="{key}"'+(' selected' if key==r["expected_state"] else '')+f'>{e(LABELS[key])}</option>' for key in ("pending","running","stopped","any"))
            form=(f'<form method="post" action="/machine-policy"><input type="hidden" name="csrf" value="{e(csrf)}">'
                  f'<input type="hidden" name="object_id" value="{e(r["object_id"])}">'
                  f'<select name="expected_state" aria-label="Oczekiwany stan">{options}</select><button>Zapisz politykę</button></form>')
        metrics=[meter("Zajęte",disk)] if storage else [meter("CPU",cpu),meter("RAM",ram,cached),meter("Dysk",disk)]
        note=usage_note(cpu,ram,disk,storage,cached) if r["display_reason"] in ("usage_high","usage_critical") else None
        items.append(Item("machines",r["object_id"],r["name"],KINDS.get(r["kind"],r["kind"]),str(r["display_state"]),
                          r["display_reason"],r["observed_at"],details,metrics,form,note=note,group=machine_group(r),
                          object_id=r["object_id"],ram_cached=cached and ram is not None))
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


def judged_machine_sample(row,kind,expected):
    """State of one stored machine sample, judged with today's policy and thresholds."""
    actual=row["actual_state"]
    if kind in ("qemu","lxc"):
        st,_=machine_state(actual,expected,True) if expected in ("pending","running","stopped","any") else (State.UNKNOWN,"")
    else:
        st=State.OK if actual in ("online","available") else State.UNKNOWN
    # Stored VM RAM is always Proxmox's value (guest cache included): capped at WARNING like the live view.
    level=usage_level(row["cpu"],row["ram"],row["disk"],ram_cached=ram_includes_cache(kind))
    if level in (State.WARNING,State.CRITICAL) and (st==State.OK or level==State.CRITICAL):
        return level
    return st


def severity_rank(value):
    return -severity(value)


def machine_history(store,machines,now):
    """{object_id: [(observed_at,state)]} for the last 24 h."""
    if not machines:return {}
    meta={r["object_id"]:(r["kind"],r["expected_state"]) for r in machines}
    out={}
    source=machines[0]["source_id"]
    for row in store.object_history("machines",now-DAY):
        if row["object_id"] in meta and row["object_id"].startswith(source+"/"):
            kind,expected=meta[row["object_id"]]
            out.setdefault(row["object_id"],[]).append((row["observed_at"],judged_machine_sample(row,kind,expected)))
    return out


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


def sparkline(points,now,level,label,name):
    """24 h line of one metric with dashed 80 % / 90 % lines. points: [(observed_at, percent)]."""
    W,H,N=318,84,96
    start=now-DAY
    sums=[[0.0,0] for _ in range(N)]
    for at,value in points:
        if value is not None and start<=at<=now:
            b=sums[min(N-1,int((at-start)/(DAY/N)))]
            b[0]+=value;b[1]+=1
    avg=[s/n if n else None for s,n in sums]
    values=[v for v in avg if v is not None]
    lo=max(0,int((min(values+[USAGE_WARNING])-8)//10*10)) if values else 70
    y=lambda v:round(H-(max(lo,min(100,v))-lo)/(100-lo)*H,1)
    colour="#ff6b6b" if level=="CRITICAL" else "#f5a524"
    parts=[f'<line x1="0" x2="{W}" y1="{y(USAGE_WARNING)}" y2="{y(USAGE_WARNING)}" stroke="#f5a524" stroke-opacity=".45" stroke-dasharray="3 4"></line>',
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
            parts.append(f'<polygon points="{seg[0][0]},{H} {pts} {seg[-1][0]},{H}" fill="{colour}" fill-opacity=".10"></polygon>')
            parts.append(f'<polyline points="{pts}" fill="none" stroke="{colour}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"></polyline>')
    # How much history there really is: from the first stored reading in the window to now.
    first=min((at for at,value in points if value is not None and start<=at<=now),default=None)
    span=now-first if first is not None else 0
    enough=len(values)>=2 and span>=HOUR
    if first is not None and span<DAY-HOUR:
        # Before the first reading there is no data: hatch it, never draw it as part of the line.
        x0=round(max(0.0,(first-start)/DAY*W),1)
        parts.insert(0,f'<rect x="0" y="0" width="{x0}" height="{H}" fill="#1a2028" fill-opacity=".55"></rect>')
        if x0>=90 and enough:
            parts.append(f'<text x="{x0/2:.1f}" y="{H-8}" text-anchor="middle" fill="#6b7482" font-family="Inter, sans-serif" font-size="11">brak danych</text>')
    if values:
        lx,ly=segments[-1][-1]
        parts.append(f'<circle cx="{lx}" cy="{ly}" r="3.5" fill="{colour}"></circle>')
    since=history_span(span)
    if not enough:
        text="Za mało danych"+(f" ({since})" if first is not None else "")
        parts.append(f'<text x="{W/2}" y="{H/2+4}" text-anchor="middle" fill="#8a94a3" font-family="Inter, sans-serif" font-size="12">{e(text)}</text>')
        spoken=f"{label} {name}: za mało danych"+(f", historia {since}" if first is not None else ", brak historii")
        trend=text
    else:
        spoken=f"{label} {name}, historia {since}: z {values[0]:.0f} do {values[-1]:.0f} procent"
        delta=values[-1]-values[0]
        trend=("Rośnie" if delta>=3 else "Spada" if delta<=-3 else "Stabilnie")+f" {since}"
    svg=(f'<svg width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="{e(spoken)}">'+"".join(parts)+'</svg>')
    return svg,trend


def history_span(seconds):
    """'od 18 min', 'od 3 godz.' or 'od 24 h' — the real length of the stored history."""
    if seconds>=DAY-HOUR/2:
        return "od 24 h"
    if seconds>=HOUR:
        return f"od {int(seconds//HOUR)} godz."
    return f"od {max(1,int(seconds//60))} min"


def ring(counts,total):
    """Status ring: OK / watch / critical / no-data arcs, the OK count in the middle."""
    C=2*3.14159265*56
    order=(("OK","#3ecf8e"),("WARNING","#f5a524"),("CRITICAL","#ff6b6b"),("UNKNOWN","#5b6573"))
    parts=['<circle cx="64" cy="64" r="56" fill="none" stroke="#1a2028" stroke-width="9"></circle>']
    present=[(k,c) for k,c in order if counts.get(k)]
    offset=0.0
    for key,colour in present:
        length=counts[key]/total*C
        if len(present)==1:
            parts.append(f'<circle cx="64" cy="64" r="56" fill="none" stroke="{colour}" stroke-width="9" transform="rotate(-90 64 64)"></circle>')
        else:
            dash=max(length-3,.1)
            parts.append(f'<circle cx="64" cy="64" r="56" fill="none" stroke="{colour}" stroke-width="9" stroke-linecap="round" '
                         f'stroke-dasharray="{dash:.1f} {C-dash:.1f}" stroke-dashoffset="{-offset:.1f}" transform="rotate(-90 64 64)"></circle>')
        offset+=length
    ok=counts.get("OK",0)
    middle=str(ok) if total else "?"
    spoken=(f'{ok} z {total} obiektów sprawnych, {counts.get("WARNING",0)} do obserwacji, '
            f'{counts.get("CRITICAL",0)} krytycznych, {counts.get("UNKNOWN",0)} bez danych') if total else "Brak monitorowanych obiektów: brak danych"
    return (f'<svg width="128" height="128" viewBox="0 0 128 128" role="img" aria-label="{e(spoken)}">'+"".join(parts)+
            f'<text x="64" y="62" text-anchor="middle" fill="#eceff3" font-family="JetBrains Mono, monospace" font-size="30" font-weight="600">{middle}</text>'
            f'<text x="64" y="84" text-anchor="middle" fill="#8a94a3" font-family="Inter, sans-serif" font-size="12">z {total} OK</text></svg>')


# ---------------------------------------------------------------- rendering

def row(item,now):
    sub=e(item.note) if item.note else short_reason(item.reason)
    summary=(f'{badge(item.state)}<span><span class="name">{e(item.name)}</span>'
             f'<span class="sub">{e(item.kind)} · {sub}</span></span>{ago(item.observed_at,now)}')
    details=''.join(f'<dt>{e(k)}</dt><dd>{v}</dd>' for k,v in item.details)
    return (f'<details class="row {norm(item.state)}{item.css}" id="{e(item.section)}-{e(item.key)}"><summary>{summary}</summary>'
            f'<div class="more"><dl>{details}</dl>{item.form}</div></details>')


def row_list(items,now,empty='Brak dostępnych danych. Nie oznacza to sprawności.'):
    if not items:
        return f'<p class="empty">{e(empty)}</p>'
    return '<div class="list">'+''.join(row(i,now) for i in items)+'</div>'


def card(body,css="",cap=None,count=None):
    head=f'<h2 class="cap">{e(cap)}'+(f'<span class="c">{e(count)}</span>' if count is not None else "")+'</h2>' if cap else ""
    return f'<section class="card{css}">{head}{body}</section>'


def machine_card(item,now):
    sub=e(item.note) if item.note else short_reason(item.reason)
    details=''.join(f'<dt>{e(k)}</dt><dd>{v}</dd>' for k,v in item.details)
    return (f'<details class="mc {norm(item.state)}" id="machines-{e(item.key)}"><summary>'
            f'<span class="mh">{badge(item.state)}<span><span class="name">{e(item.name)}</span>'
            f'<span class="sub">{e(item.kind)} · {sub}</span></span>{ago(item.observed_at,now)}</span>'
            f'<span class="meters">{"".join(item.metrics or ())}</span>'
            f'<span class="mf"><span>Ostatnie 24 h{"<br>* RAM z Proxmox, z cache gościa" if item.ram_cached else ""}</span>{item.strip}</span></summary>'
            f'<div class="more"><dl>{details}</dl>{item.form}</div></details>')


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
            out.append(f'<a class="line {norm(st)}" href="/{section}#{e(section)}-{e(m.key)}">{badge(st)}<span><span class="name">{e(m.name)}</span>'
                       f'<span class="sub">{e(label)} · {sub}</span></span>{ago(seen,now)}</a>')
            continue
        noun=plural(len(members),"obiekt","obiekty","obiektów")
        names=''.join(f'<li><a href="/{section}#{e(section)}-{e(m.key)}">{e(m.name)}</a></li>' for m in members)
        out.append(f'<details class="row group {norm(st)}"><summary>{badge(st)}<span><span class="name">{e(label)}: {len(members)} {noun}</span>'
                   f'<span class="sub">{short_reason(why)}</span></span>{ago(seen,now)}</summary>'
                   f'<div class="more"><p>{reason(why)}</p><ul class="names">{names}</ul></div></details>')
    return out


def counts_of(items):
    counts={}
    for i in items:
        if i.informational:continue
        k=bucket(i.state)
        counts[k]=counts.get(k,0)+1
    return counts


KPI_WORDS={"machines":"sprawnych","backups":"w terminie","services":"odpowiada","automation":"wykonanych","sentinel":"online"}


def kpi(section,items,configured,strip_html,link=True):
    label=dict(SECTIONS)[section]
    tag,href=("a",f' href="/{section}"') if link else ("div","")
    if not configured:
        return (f'<{tag} class="kpi"{href}><span class="kl"><span class="kn">{e(label)}</span>'
                f'<span class="big UNKNOWN">—<small>źródło nieskonfigurowane</small></span></span>'
                f'<span class="strip"><span class="b GAP" role="img" aria-label="Luka monitoringu">⊘</span><span class="sc">LUKA</span></span></{tag}>')
    counts=counts_of(items)
    total=sum(counts.values())
    values=[i.state for i in items if not i.informational]
    level=norm(summary_state(values)) if values else "UNKNOWN"
    ok=counts.get("OK",0)
    word=KPI_WORDS[section] if ok==total else f"z {total} {KPI_WORDS[section]}"
    if not total:
        number,word="—","brak obiektów"
    else:
        number=str(ok)
    return (f'<{tag} class="kpi"{href}><span class="kl"><span class="kn">{e(label)}</span>'
            f'<span class="big {level if level!="OK" else ""}">{e(number)}<small>{e(word)}</small></span></span>{strip_html}</{tag}>')


def watch_cards(items,machines_by_id,store,now):
    """One card per resource at or above 80 %: value, 24 h sparkline, thresholds."""
    cards=[]
    rows=[]
    for item in items:
        r=machines_by_id.get(item.object_id)
        if r is None or item.state not in ("WARNING","CRITICAL") or item.reason not in ("usage_high","usage_critical"):continue
        cpu,ram,disk=usage(r["display_metrics"])
        cached=ram_includes_cache(r["kind"])
        storage=r["kind"]=="storage"
        for label,column,value,c in ((("Zajęte","disk",disk,False),) if storage else
                                     (("CPU","cpu",cpu,False),("RAM z cache" if cached else "RAM","ram",ram,cached),("Dysk","disk",disk,False))):
            if value is not None and value>=USAGE_WARNING:
                rows.append((value,item,label,column,c))
    rows.sort(key=lambda x:-x[0])
    for value,item,label,column,cached in rows:
        level=capped(value,cached)
        history=[(h["observed_at"],h[column]) for h in store.object_history("machines",now-DAY,item.object_id)]
        svg,trend=sparkline(history,now,level,label,item.name)
        threshold=USAGE_CRITICAL if level=="CRITICAL" else USAGE_WARNING
        if cached:
            trend+=" · z cache gościa, maks. obserwacja"
        cards.append(f'<section class="card {level}"><div class="wh"><div class="wl"><span class="lab">{"KRYTYCZNE" if level=="CRITICAL" else "DO OBSERWACJI"}</span>'
                     f'<a class="wt" href="/machines#machines-{e(item.key)}" style="color:inherit">{e(item.name)} · {e(label)}</a>'
                     f'<span class="ws">{e(trend)} · próg {threshold:.0f}%</span></div><span class="wv">{value:.0f}%</span></div>'
                     f'<div class="spark">{svg}</div><div class="axis" aria-hidden="true"><span>-24h</span><span>-12h</span><span>teraz</span></div></section>')
    return cards


def top_usage(machines,limit=4):
    entries=[]
    for r in machines:
        cpu,ram,disk=usage(r["display_metrics"])
        cached=ram_includes_cache(r["kind"])
        if r["kind"]=="storage":
            entries.append((disk,r["name"],"zajęte",False))
        else:
            entries+=[(cpu,r["name"],"CPU",False),(ram,r["name"],"RAM z cache" if cached else "RAM",cached),(disk,r["name"],"dysk",False)]
    entries=sorted((x for x in entries if x[0] is not None),key=lambda x:-x[0])[:limit]
    if not entries:
        return '<p class="empty">Brak odczytów zajęcia zasobów.</p>'
    out=[]
    for value,name,label,cached in entries:
        level=capped(value,cached)
        out.append(f'<div class="use lv-{level}"><div class="ut"><span class="un">{e(name)} <span>· {e(label)}</span></span>'
                   f'<span class="uv">{value:.0f}%</span></div><div class="track"><i style="width:{value:.0f}%"></i></div></div>')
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
        f'<details class="row gap"><summary>{gap_badge()}<span><span class="name">{e(name)}</span>'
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
GROUPS=(("host","Host"),("vm","VM"),("ct","Kontenery"),("storage","Storage"),("offline","Planowo wyłączone"))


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
    hero=(f'<section class="card hero span" aria-label="Stan ogólny: {e(LABELS[level] if level in LABELS else level)}">{ring(counts,total)}'
          f'<div class="hx">{live}<h1 class="{level}">{e(headline)}</h1><span class="sub">{" · ".join(sub)}</span></div></section>')
    out=[hero]
    problems=attention(monitored,now,skip_usage_warnings=True)
    if problems:
        out.append(card('<div class="list">'+"".join(problems)+'</div>',css=" span",cap="Wymagają uwagi",count=len(problems)))
    if active:
        out.append(card(row_list(event_items(active),now),css=" span CRITICAL",cap="Aktywne incydenty",count=len(active)))
    rows="".join(kpi(k,by_section[k],configured[k],strip(hourly(section_history(scheduler,k,machines_hist,now),now),dict(SECTIONS)[k],now))
                 for k in ("machines","backups","services","automation"))
    out.append(f'<section class="card" aria-label="Podsumowanie źródeł">{rows}</section>')
    machines_by_id={r["object_id"]:r for r in machines}
    out+=watch_cards(by_section["machines"],machines_by_id,scheduler.store,now)
    if configured["machines"]:
        out.append(card(top_usage(machines),cap="Największe zajęcie"))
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
    """Top card of a list section: count + 24 h strip, then the section's problems first."""
    return f'<section class="card">{kpi(section,items,configured,strip_html,link=False)}</section>'


def problems_card(items,now):
    problems=attention(items,now)
    return card('<div class="list">'+"".join(problems)+'</div>',cap="Wymagają uwagi",count=len(problems)) if problems else ""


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
    machines_hist=machine_history(scheduler.store,machines,now) if section in ("dashboard","machines") else {}
    sect_strip=lambda key:strip(hourly(section_history(scheduler,key,machines_hist,now),now),dict(SECTIONS)[key],now)
    if section=="dashboard":
        content=dashboard(scheduler,by_section,configured,machines,machines_hist,backups,active,now)
    elif section=="machines":
        items=by_section["machines"]
        for item in items:
            item.strip=strip(hourly(machines_hist.get(item.object_id,[]),now),f"{item.name}",now,small=True)
        content=section_head("machines",items,configured["machines"],sect_strip("machines"))+problems_card(items,now)
        if not items:
            content+=card(f'<p class="empty">{"Brak danych z Proxmox." if configured["machines"] else "Źródło Proxmox nie jest skonfigurowane."}</p>')
        for key,label in GROUPS:
            members=[i for i in items if i.group==key]
            if members:
                content+=(f'<section aria-label="{e(label)}"><h2 class="cap" style="padding:6px 4px 10px">{e(label)}<span class="c">{len(members)}</span></h2>'
                          '<div class="mgrid">'+"".join(machine_card(i,now) for i in members)+'</div></section>')
        content+='<p class="note">Dotknij karty, aby zobaczyć szczegóły i politykę. Dla VM dysk to główny system plików (/), gdy agent gościa go raportuje. „—” to brak danych, nie 0%. Pasek 24 h: jedna kreska na godzinę, szara = brak próbek.</p>'
    elif section=="backups":
        items=by_section["backups"]
        content=section_head("backups",items,configured["backups"],sect_strip("backups"))+problems_card(items,now)
        content+=card(row_list(items,now,"Brak danych o kopiach." if configured["backups"] else "Odczyt kopii zapasowych nie jest skonfigurowany."),cap="Plany kopii",count=len(items))
        uncovered=missing_backup_plans(machines,backups) if configured["backups"] and backups else []
        if uncovered:
            names=", ".join(f'{r["name"]} ({r["object_id"].rsplit("/",1)[-1]})' for r in uncovered)
            content+=f'<p class="note">Maszyny z polityką „Uruchomiona” bez żadnego planu kopii w Proxmox: {e(names)}.</p>'
        content+='<p class="note">Obecność archiwum nie potwierdza możliwości odtworzenia.</p>'
    elif section=="services":
        items=by_section["services"]
        content=section_head("services",items,configured["services"],sect_strip("services"))+problems_card(items,now)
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
            chips="".join(f'<a class="chip {norm(i.state)}" href="#services-{e(i.key)}" title="{e(i.kind)} · {short_reason(i.reason)}">{badge(i.state)}<span>{e(i.name)}</span></a>' for i in members)
            samples=[s for i in members for s in history.get(i.key,[])]
            blocks.append(f'<section class="card {level if level in ("WARNING","CRITICAL") else ""}"><div class="sh"><span class="sn"><span class="st">{e(server)}</span>'
                          f'<span class="ss">{ok}/{len(members)} OK</span></span>{strip(hourly(samples,now),f"Usługi {server}",now,small=True)}</div>'
                          f'<div class="chips">{chips}</div><details class="fold"{" open" if level not in ("OK",) else ""}><summary>Szczegóły kontroli ({len(members)})</summary>{row_list(members,now)}</details></section>')
        content+='<div class="cols">'+"".join(blocks)+'</div>' if blocks else ""
    elif section=="sentinel":
        items=by_section["sentinel"]
        if not configured["sentinel"]:
            content=section_head("sentinel",items,False)+card('<p class="empty">Źródło Sentinel nie jest skonfigurowane (brak tokenu Hubu tylko do odczytu). Stan agentów: brak danych.</p>')
        else:
            content=(section_head("sentinel",items,True,'<span class="strip"><span class="sc">BEZ HISTORII</span></span>')
                     +problems_card(items,now)+card(row_list(items,now),cap="Agenci",count=len(items)))
    elif section=="automation":
        items=by_section["automation"]
        content=section_head("automation",items,configured["automation"],sect_strip("automation"))+problems_card(items,now)
        content+=card(row_list(items,now,"Brak danych o automatyzacjach." if configured["automation"] else "Odczyt automatyzacji nie jest skonfigurowany."),cap="Zadania",count=len(items))
        content+='<p class="note">Źródło: historia zadań vzdump w Proxmox (tylko odczyt). Inne automatyzacje (cron, timery systemd) nie mają zweryfikowanego źródła.</p>'
    elif section=="events":
        items=event_items(events)
        n=len(active)
        level=norm(summary_state([r["state"] for r in active])) if active else ""
        content=(f'<section class="card"><div class="kpi"><span class="kl"><span class="kn">Incydenty</span>'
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
        gaps=monitoring_gaps(settings,configured,backups,get_automation(scheduler,now))
        content=('<div class="cols">'+card(kv(rows),cap="Powiadomienia")+card(kv(sources),cap="Źródła danych")+card(kv(thresholds),cap="Progi zajęcia zasobów")
                 +'</div>'+f'<section class="card" id="luki"><h2 class="cap">Luki monitoringu<span class="c">{len(gaps)}</span></h2>{gap_list(gaps)}</section>'
                 +'<p class="note">Konfiguracja źródeł i sekretów jest przechowywana lokalnie. Politykę oczekiwanego stanu maszyny można zmienić w zakładce Maszyny, '
                 'o ile nie jest ustawiona w pliku konfiguracji.</p>')
    links=nav_links(section,counts)
    heading='' if section=="dashboard" else f'<h1 class="ptitle">{e(title)}</h1>'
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
