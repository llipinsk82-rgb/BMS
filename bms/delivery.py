"""Local, opt-in notification delivery. No remote administration or token logging."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import re
import socket
import ssl
from .models import State, utc_now


@dataclass(frozen=True, slots=True)
class TelegramSettings:
    token_file: Path
    chat_id_file: Path
    interval: float = 5
    timeout: float = 5
    max_attempts: int = 6

    def __post_init__(self):
        if not isinstance(self.token_file,Path) or not isinstance(self.chat_id_file,Path):
            raise ValueError("invalid Telegram credential paths")
        if type(self.interval) not in (int,float) or not 1<=self.interval<=60 or type(self.timeout) not in (int,float) or not 1<=self.timeout<=15:
            raise ValueError("invalid notification timing")
        if type(self.max_attempts) is not int or not 1<=self.max_attempts<=10:
            raise ValueError("invalid retry limit")


@dataclass(frozen=True, slots=True)
class WatchdogSettings:
    ping_id_file: Path
    interval: float = 60
    timeout: float = 5

    def __post_init__(self):
        if not isinstance(self.ping_id_file,Path):
            raise ValueError("invalid watchdog credential path")
        if type(self.interval) not in (int,float) or not 60<=self.interval<=3600 or type(self.timeout) not in (int,float) or not 1<=self.timeout<=15:
            raise ValueError("invalid watchdog timing")


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    status: str
    retry_after: int | None = None

    def __post_init__(self):
        if self.status not in ("SENT","RETRY","FAILED","UNCERTAIN"):
            raise ValueError("invalid delivery result")
        if self.retry_after is not None and (type(self.retry_after) is not int or self.retry_after<1):
            raise ValueError("invalid retry delay")


def _https_post(host,path,body,timeout):
    # No requests through an environment proxy, no redirects and no URL logging.
    conn=http.client.HTTPSConnection(host,timeout=timeout,context=ssl.create_default_context())
    try:
        conn.request("POST",path,body=body,headers={"Content-Type":"application/json"})
        res=conn.getresponse()
        raw=res.read(65537)
        if len(raw)>65536:
            raise ValueError("response limit exceeded")
        return res.status,raw
    finally:
        conn.close()


def send_telegram(token,chat_id,message,timeout,*,transport=_https_post):
    if not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{10,100}",token) or not re.fullmatch(r"-?[0-9]{1,20}",chat_id):
        return DeliveryResult("FAILED")
    body=json.dumps({"chat_id":chat_id,"text":message},ensure_ascii=False).encode()
    try:
        status,raw=transport("api.telegram.org","/bot"+token+"/sendMessage",body,timeout)
        if status==429:
            delay=60
            try:
                n=json.loads(raw).get("parameters",{}).get("retry_after")
                if type(n) is int and 1<=n<=2147483647:
                    delay=n
            except (ValueError,AttributeError):
                pass
            return DeliveryResult("RETRY",delay)
        if 500<=status<=599:
            return DeliveryResult("RETRY")
        if status!=200:
            return DeliveryResult("FAILED")
        data=json.loads(raw)
        if isinstance(data,dict) and data.get("ok") is True and isinstance(data.get("result"),dict) and type(data["result"].get("message_id")) is int:
            return DeliveryResult("SENT")
        return DeliveryResult("UNCERTAIN")
    except (socket.gaierror,ConnectionRefusedError,ssl.SSLCertVerificationError):
        return DeliveryResult("RETRY")
    except (OSError,ValueError,http.client.HTTPException):
        # The request may already have been accepted. Do not blindly resend.
        return DeliveryResult("UNCERTAIN")


TELEGRAM_LIMIT = 4096
MESSAGE_TZ = "Europe/London"  # same zone as the panel
KIND_LABELS = {"qemu":"VM","lxc":"LXC","node":"węzeł","storage":"storage","http":"HTTP","tcp":"TCP","tls":"TLS","dns":"DNS"}
# Suggested actions are read-only checks for the operator; BMS never repairs anything itself.
ACTIONS = (("service_","Sprawdź, czy usługa działa i czy port jest osiągalny."),
           ("probe_","Sprawdź, czy usługa działa i czy port jest osiągalny."),
           ("http_","Sprawdź odpowiedź endpointu i logi aplikacji."),
           ("tls_","Sprawdź certyfikat TLS i jego odnowienie."),
           ("dns_","Sprawdź rekordy DNS."),
           ("backup_","Sprawdź zadanie kopii w Proxmox i miejsce w magazynie."),
           ("automation_","Sprawdź historię zadania w Proxmox."),
           ("agent_","Sprawdź agenta Sentinel na maszynie."),
           ("usage_","Sprawdź zajęcie zasobu i trend 24 h w panelu."),
           ("unexpected_machine_state","Sprawdź stan maszyny w Proxmox i oczekiwany stan w panelu."))
FALLBACK_CAUSE = "Kontrola wykryła problem wymagający sprawdzenia."
FALLBACK_ACTION = "Sprawdź szczegóły w panelu BMS."


def _reason_text(reason):
    try:
        from .panel import REASONS
    except Exception:
        REASONS = {}
    text = REASONS.get(reason) if isinstance(reason,str) else None
    return text or FALLBACK_CAUSE


def _action(reason):
    for prefix,text in ACTIONS:
        if isinstance(reason,str) and reason.startswith(prefix):
            return text
    return FALLBACK_ACTION


def _clock(ts, fmt="%d.%m.%Y %H:%M %Z"):
    from zoneinfo import ZoneInfo
    try:
        return datetime.fromtimestamp(ts,ZoneInfo(MESSAGE_TZ)).strftime(fmt)
    except (TypeError,ValueError,OSError,OverflowError):
        return "—"


def format_duration(seconds):
    if type(seconds) not in (int,float) or seconds!=seconds or seconds<0:
        return "nieznany"
    seconds=int(seconds)
    if seconds<60:
        return "< 1 min"
    days,rest=divmod(seconds,86400)
    hours,minutes=rest//3600,rest%3600//60
    if days:
        return f"{days} d {hours} godz."
    if hours:
        return f"{hours} godz. {minutes} min"
    return f"{minutes} min"


def _object_line(row):
    name=row.get("object_name") or row.get("object_id") or row.get("check_id") or "nieznany"
    kind=KIND_LABELS.get(row.get("object_kind"))
    return f"Obiekt: {name} ({kind})" if kind else f"Obiekt: {name}"


def _fit(text):
    return text if len(text)<=TELEGRAM_LIMIT else text[:TELEGRAM_LIMIT-1]+"…"


def format_message(row, now=None):
    """Plain-text Polish message (no parse_mode, so no markup escaping is needed).

    Built only from stored codes and inventory names: never tokens, URLs or raw logs.
    """
    now=utc_now() if now is None else now
    incident=f"BMS-{row['incident_id']:06d}"
    opened=row.get("opened_at")
    cause=_reason_text(row.get("reason"))
    tail=f"Kontrola: {row.get('check_id')} · kod: {row.get('reason')}"
    if row["event"]=="RECOVERY":
        closed=row.get("closed_at")
        span=format_duration(closed-opened) if type(closed) in (int,float) and type(opened) in (int,float) else "nieznany"
        lines=["🟢 PRZYWRÓCONO · BlackServ",_object_line(row),f"Była przyczyna: {cause}",
               f"Czas trwania: {span} (od {_clock(opened)} do {_clock(closed,'%H:%M %Z')})",
               f"Incydent: {incident}","Działanie: brak wymaganych; obserwuj, czy problem nie wraca.",tail]
        return _fit("\n".join(lines))
    critical=row.get("incident_state")=="CRITICAL"
    head="🔴 KRYTYCZNY · BlackServ" if critical else "🟠 OSTRZEŻENIE · BlackServ"
    span=format_duration(now-opened) if type(opened) in (int,float) else "nieznany"
    lines=[head,_object_line(row),f"Przyczyna: {cause}",f"Trwa: {span} (od {_clock(opened)})",
           f"Incydent: {incident}",f"Zalecane: {_action(row.get('reason'))}",tail]
    return _fit("\n".join(lines))


def format_test_message(now=None):
    """Channel test text. Formatting only: BMS has no live test-send path."""
    now=utc_now() if now is None else now
    return "\n".join(["🔵 TEST · BlackServ","Kanał Telegram działa. To wiadomość testowa.",
                      f"Wysłano: {_clock(now)}","Działanie: brak."])


class Outbox:
    def __init__(self,store,policies):
        self.store,self.policies=store,policies

    def recover_interrupted(self):
        with self.store.connection() as db:
            db.execute("UPDATE notification_outbox SET state='UNCERTAIN' WHERE state='SENDING'")

    def claim(self,now):
        from .incidents import _suppressed
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            rows=db.execute("""SELECT o.*,i.check_id,i.opened_at,i.closed_at,i.state AS incident_state,
                       i.reason,i.suppressed_by,s.state AS current_state,s.observed_at,c.stale_after,
                       c.object_id,inv.name AS object_name,inv.kind AS object_kind
                       FROM notification_outbox o JOIN incidents i ON i.id=o.incident_id
                       JOIN checks c ON c.check_id=i.check_id LEFT JOIN current_state s ON s.check_id=i.check_id
                       LEFT JOIN inventory inv ON inv.object_id=c.object_id
                       WHERE o.state IN ('PENDING','RETRY','DEFERRED') AND o.next_attempt<=?
                       ORDER BY o.created_at,o.id LIMIT 100""",(now,)).fetchall()
            for raw in rows:
                row=dict(raw)
                policy=self.policies.get(row["check_id"])
                if policy is None:
                    db.execute("UPDATE notification_outbox SET state='HELD' WHERE id=?",(row["id"],))
                    continue
                if row["event"]=="OPEN":
                    if row["closed_at"] is not None:
                        db.execute("UPDATE notification_outbox SET state='CANCELLED' WHERE id=?",(row["id"],))
                        continue
                    fresh=row["observed_at"] is not None and 0<=now-row["observed_at"]<row["stale_after"]
                    if not fresh or row["current_state"] not in ("WARNING","CRITICAL") or _suppressed(db,policy,now):
                        db.execute("UPDATE notification_outbox SET state='HELD' WHERE id=?",(row["id"],))
                        continue
                else:
                    opened=db.execute("SELECT state FROM notification_outbox WHERE incident_id=? AND event='OPEN'",(row["incident_id"],)).fetchone()
                    if not opened or opened[0] not in ("SENT","UNCERTAIN"):
                        if not opened or opened[0] not in ("SENDING",):
                            db.execute("UPDATE notification_outbox SET state='CANCELLED' WHERE id=?",(row["id"],))
                        continue
                    if policy.maintenance_until>now:
                        db.execute("UPDATE notification_outbox SET next_attempt=? WHERE id=?",(policy.maintenance_until,row["id"]))
                        continue
                db.execute("UPDATE notification_outbox SET state='SENDING',attempts=attempts+1 WHERE id=?",(row["id"],))
                row["attempts"]+=1
                return row
        return None

    def finish(self,row,result,now,max_attempts):
        state=result.status
        retry=now
        if state=="RETRY":
            if row["attempts"]>=max_attempts:
                state="FAILED"
            else:
                retry=now+max(min(900,5*2**(row["attempts"]-1)),result.retry_after or 0)
        with self.store.connection() as db:
            db.execute("UPDATE notification_outbox SET state=?,next_attempt=? WHERE id=? AND state='SENDING'",(state,retry,row["id"]))

    def channel_status(self):
        with self.store.connection() as db:
            return {r[0]:r[1] for r in db.execute("SELECT state,count(*) FROM notification_outbox GROUP BY state")}


async def delivery_once(outbox,settings,*,sender=send_telegram,now=None):
    from .runtime import read_secret
    now=utc_now() if now is None else now
    try:
        token=read_secret(settings.token_file)
        chat_id=read_secret(settings.chat_id_file)
    except (OSError,ValueError):
        return "credentials_unavailable"
    row=outbox.claim(now)
    if row is None:
        return "idle"
    try:
        result=await asyncio.to_thread(sender,token,chat_id,format_message(row,now),settings.timeout)
    except Exception:
        result=DeliveryResult("UNCERTAIN")
    outbox.finish(row,result,utc_now() if now is None else now,settings.max_attempts)
    return result.status


def watchdog_allowed(scheduler):
    if not scheduler.healthy() or not scheduler.checks:
        return False
    # A fresh scheduler heartbeat alone is insufficient if configured probes never ran.
    for check_id in scheduler.checks:
        row=scheduler.store.current(check_id)
        if row["observed_at"] is None or row["state"]=="STALE":
            return False
    return True


def send_watchdog(ping_id,timeout,*,transport=_https_post):
    if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",ping_id):
        return False
    try:
        status,raw=transport("hc-ping.com","/"+ping_id,b"",timeout)
        return status==200
    except (OSError,ValueError,http.client.HTTPException):
        return False


async def watchdog_once(scheduler,settings,*,sender=send_watchdog):
    from .runtime import read_secret
    try:
        if not watchdog_allowed(scheduler):
            return "scheduler_not_ready"
        ping_id=read_secret(settings.ping_id_file)
        return "sent" if await asyncio.to_thread(sender,ping_id,settings.timeout) else "failed"
    except (OSError,ValueError):
        return "credentials_unavailable"


async def worker_loop(stop_event,interval,action,status,*,key):
    while not stop_event.is_set():
        try:
            status[key]=await action()
        except asyncio.CancelledError:
            raise
        except Exception:
            # Channel errors must not stop local monitoring or expose credential details.
            status[key]="worker_error"
        try:
            await asyncio.wait_for(stop_event.wait(),timeout=interval)
        except TimeoutError:
            pass
