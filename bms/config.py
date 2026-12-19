from dataclasses import dataclass
from pathlib import Path
import re
import tomllib
from urllib.parse import urlsplit
from .models import validate_id, CheckSpec
from .services import ServiceSettings
from .incidents import IncidentPolicy
from .adapters.sentinel import SentinelSettings
from .adapters.guest_telemetry import GuestTelemetrySettings
from .delivery import TelegramSettings, WatchdogSettings
from .panel import PanelSettings
from .automation import ExternalVzdump


def valid_dns_name(value) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= 253 or not value.isascii():
        return False
    return all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
               for label in value.rstrip(".").split("."))


@dataclass(frozen=True, slots=True)
class ProxmoxSettings:
    source_id: str
    origin: str
    token_id: str
    token_file: Path
    ca_file: Path | None = None
    interval: float = 60.0
    timeout: float = 10.0
    stale_after: float = 180.0
    guest_filesystem_enabled: bool = False
    backup_enabled: bool = False
    backup_timezone: str | None = None
    backup_interval: float = 300.0
    backup_timeout: float = 30.0
    backup_stale_after: float = 900.0
    backup_grace_seconds: float = 3600.0
    # Certificate name to verify when the origin host (e.g. a LAN address) is not in the
    # certificate. Verification stays on; only the expected name changes.
    tls_server_name: str | None = None
    # Declarative expected state per guest VMID (qemu or lxc). Overrides the policy saved in the
    # panel; VMIDs listed nowhere keep the panel policy (default: pending -> UNKNOWN).
    expected_running: tuple[int, ...] = ()
    expected_offline: tuple[int, ...] = ()
    # Daily vzdump runs started outside Proxmox plans, declared with their UTC window.
    external_vzdump: tuple[ExternalVzdump, ...] = ()

    def __post_init__(self):
        validate_id(self.source_id)
        if any(x in self.source_id for x in ('/', ':')) or self.source_id in ('.', '..'):
            raise ValueError("invalid Proxmox source ID")
        p = urlsplit(self.origin)
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.path not in ('','/') or p.query or p.fragment:
            raise ValueError("Proxmox origin must be HTTPS")
        if not isinstance(self.token_id, str) or not self.token_id or any(c.isspace() for c in self.token_id):
            raise ValueError("invalid token identity")
        if self.tls_server_name is not None and not valid_dns_name(self.tls_server_name):
            raise ValueError("invalid TLS server name")
        if not isinstance(self.token_file, Path) or self.ca_file is not None and not isinstance(self.ca_file, Path):
            raise ValueError("invalid credential or CA path")
        CheckSpec(f"{self.source_id}/discovery", self.source_id, self.interval, self.timeout, self.stale_after)
        if self.timeout > 30:
            raise ValueError("source timeout exceeds limit")
        if type(self.guest_filesystem_enabled) is not bool:
            raise ValueError("invalid guest filesystem configuration")
        if type(self.backup_enabled) is not bool or (self.backup_timezone is not None and (not isinstance(self.backup_timezone, str) or not self.backup_timezone)):
            raise ValueError("invalid backup configuration")
        CheckSpec(f"{self.source_id}/backups", self.source_id, self.backup_interval,
                  self.backup_timeout, self.backup_stale_after)
        if self.backup_timeout > 120 or type(self.backup_grace_seconds) not in (int, float) or not 0 <= self.backup_grace_seconds <= 604800:
            raise ValueError("invalid backup timeout or grace period")
        for ids in (self.expected_running, self.expected_offline):
            if (not isinstance(ids, tuple) or len(ids) > 10000 or len(set(ids)) != len(ids)
                    or any(type(v) is not int or not 1 <= v <= 999999999 for v in ids)):
                raise ValueError("invalid machine policy list")
        if set(self.expected_running) & set(self.expected_offline):
            raise ValueError("machine listed as both running and offline")
        if (not isinstance(self.external_vzdump, tuple) or len(self.external_vzdump) > 16
                or any(not isinstance(j, ExternalVzdump) for j in self.external_vzdump)
                or len({j.job_id for j in self.external_vzdump}) != len(self.external_vzdump)):
            raise ValueError("invalid external vzdump jobs")
        if self.external_vzdump and not self.backup_enabled:
            raise ValueError("external vzdump jobs need backup_enabled")

    def configured_policy(self, kind: str, object_id: str) -> str | None:
        """Expected state from configuration for a guest, or None when the panel policy applies."""
        vmid = object_id.rsplit("/", 1)[-1]
        if kind not in ("qemu", "lxc") or not vmid.isdecimal():
            return None
        vmid = int(vmid)
        return "running" if vmid in self.expected_running else "stopped" if vmid in self.expected_offline else None


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= limit and not any(ord(c) < 32 for c in value)


@dataclass(frozen=True, slots=True)
class KnownGap:
    """Something BMS knowingly does not monitor: shown as a gap, never as an object state."""
    name: str
    reason: str
    close: str

    def __post_init__(self):
        if not (_text(self.name, 120) and _text(self.reason, 300) and _text(self.close, 300)):
            raise ValueError("invalid known gap")


@dataclass(frozen=True, slots=True)
class Settings:
    database: Path
    concurrency: int = 4
    scheduler_tick: float = 1.0
    health_max_age: float = 15.0
    sample_retention_days: int = 7
    sample_limit_per_check: int = 25000
    retention_interval: float = 3600.0
    proxmox: ProxmoxSettings | None = None
    services: tuple[ServiceSettings, ...] = ()
    incidents: tuple[IncidentPolicy, ...] = ()
    sentinel: SentinelSettings | None = None
    guest_telemetry: GuestTelemetrySettings | None = None
    telegram: TelegramSettings | None = None
    watchdog: WatchdogSettings | None = None
    panel: PanelSettings | None = None
    known_gaps: tuple[KnownGap, ...] = ()

    def __post_init__(self):
        if self.guest_telemetry is not None:
            guest = self.guest_telemetry
            if (self.sentinel is not None and
                    (guest.source_id == self.sentinel.source_id or guest.token_file == self.sentinel.token_file)):
                raise ValueError("guest telemetry requires its own source ID and credential file")
            if self.proxmox is not None and guest.source_id in (
                self.proxmox.source_id, self.proxmox.source_id + "/backups"
            ):
                raise ValueError("guest telemetry requires its own source ID")
        if type(self.concurrency) is not int or not 1 <= self.concurrency <= 16:
            raise ValueError("concurrency must be an integer between 1 and 16")
        for name, low, high in (("scheduler_tick", .05, 10), ("health_max_age", 1, 300), ("retention_interval", 1, 86400)):
            value = getattr(self, name)
            if type(value) not in (int, float) or not low <= value <= high:
                raise ValueError(f"invalid {name}")
        if self.health_max_age <= self.scheduler_tick * 2:
            raise ValueError("health_max_age must exceed two scheduler ticks")
        for name, high in (("sample_retention_days", 365), ("sample_limit_per_check", 100000)):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= high:
                raise ValueError(f"invalid {name}")
        if not isinstance(self.database, Path):
            raise ValueError("database must be a Path")
        if not isinstance(self.known_gaps, tuple) or len(self.known_gaps) > 64 or any(not isinstance(g, KnownGap) for g in self.known_gaps):
            raise ValueError("invalid known gaps")


def load_settings(path: Path) -> Settings:
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    allowed = set(Settings.__dataclass_fields__)
    if set(data) - allowed or not isinstance(data.get("database"), str) or not data["database"].strip():
        raise ValueError("invalid or unknown configuration keys")
    data["database"] = Path(data["database"])
    if not data["database"].is_absolute():
        data["database"] = path.parent / data["database"]
    if "proxmox" in data:
        source = data["proxmox"]
        if not isinstance(source, dict) or set(source) - set(ProxmoxSettings.__dataclass_fields__):
            raise ValueError("unknown Proxmox configuration keys")
        required = ("source_id", "origin", "token_id", "token_file")
        if any(not isinstance(source.get(k), str) or not source[k].strip() for k in required):
            raise ValueError("incomplete Proxmox configuration")
        for key in ("token_file", "ca_file"):
            if key in source:
                if not isinstance(source[key], str) or not source[key].strip():
                    raise ValueError("invalid source file path")
                source[key] = path.parent / Path(source[key])
        for key in ("expected_running", "expected_offline"):
            if key in source:
                if not isinstance(source[key], list):
                    raise ValueError("invalid machine policy list")
                source[key] = tuple(source[key])
        if "external_vzdump" in source:
            jobs = source["external_vzdump"]
            if not isinstance(jobs, list) or any(not isinstance(j, dict) or set(j) - set(ExternalVzdump.__dataclass_fields__) for j in jobs):
                raise ValueError("invalid external vzdump jobs")
            source["external_vzdump"] = tuple(ExternalVzdump(**j) for j in jobs)
        data["proxmox"] = ProxmoxSettings(**source)
    if "services" in data:
        rows = data["services"]
        if not isinstance(rows, list) or len(rows)>256:
            raise ValueError("invalid services configuration")
        for row in rows:
            if not isinstance(row, dict) or set(row)-set(ServiceSettings.__dataclass_fields__):
                raise ValueError("unknown service configuration keys")
            if "ca_file" in row:
                row["ca_file"] = path.parent / Path(row["ca_file"])
        data["services"] = tuple(ServiceSettings(**row) for row in rows)
    if "incidents" in data:
        rows=data["incidents"]
        if not isinstance(rows,list) or len(rows)>256 or any(not isinstance(row,dict) or set(row)-set(IncidentPolicy.__dataclass_fields__) for row in rows):
            raise ValueError("invalid incident policies")
        data["incidents"]=tuple(IncidentPolicy(**row) for row in rows)
    if "sentinel" in data:
        source=data["sentinel"]
        if not isinstance(source,dict) or set(source)-set(SentinelSettings.__dataclass_fields__):
            raise ValueError("invalid Sentinel configuration")
        for key in ("token_file","ca_file"):
            if key in source:
                if not isinstance(source[key],str) or not source[key].strip():
                    raise ValueError("invalid Sentinel file path")
                source[key]=path.parent/Path(source[key])
        data["sentinel"]=SentinelSettings(**source)
    if "guest_telemetry" in data:
        source=data["guest_telemetry"]
        if not isinstance(source,dict) or set(source)-set(GuestTelemetrySettings.__dataclass_fields__):
            raise ValueError("invalid guest telemetry configuration")
        for key in ("token_file","ca_file"):
            if key in source:
                if not isinstance(source[key],str) or not source[key].strip():
                    raise ValueError("invalid guest telemetry file path")
                source[key]=path.parent/Path(source[key])
        data["guest_telemetry"]=GuestTelemetrySettings(**source)
    for section,kind,paths in (("telegram",TelegramSettings,("token_file","chat_id_file")),("watchdog",WatchdogSettings,("ping_id_file",))):
        if section in data:
            row=data[section]
            if not isinstance(row,dict) or set(row)-set(kind.__dataclass_fields__):
                raise ValueError("invalid notification configuration")
            for key in paths:
                if not isinstance(row.get(key),str) or not row[key].strip():
                    raise ValueError("invalid notification credential path")
                row[key]=path.parent/Path(row[key])
            data[section]=kind(**row)
    if "known_gaps" in data:
        rows=data["known_gaps"]
        if not isinstance(rows,list) or any(not isinstance(r,dict) or set(r)!={"name","reason","close"} for r in rows):
            raise ValueError("invalid known gaps")
        data["known_gaps"]=tuple(KnownGap(**r) for r in rows)
    if "panel" in data:
        row=data["panel"]
        if (not isinstance(row,dict) or not {"username","password_file"}<=set(row)<={"username","password_file","public_origin"}
                or not isinstance(row["password_file"],str) or not row["password_file"].strip()):
            raise ValueError("invalid panel configuration")
        row["password_file"]=path.parent/Path(row["password_file"])
        data["panel"]=PanelSettings(**row)
    return Settings(**data)
