"""Compose configured read-only source probes without depending on Sentinel."""
import os
from pathlib import Path
import stat
from .adapters.proxmox import ProxmoxClient
from .config import Settings, ProxmoxSettings
from .discovery import ProxmoxDiscovery
from .backup_poll import BackupPoll
from .models import CheckSpec, Observation, State, utc_now
from .scheduler import Scheduler
from .storage import Store
from .services import probe_service
from .adapters.sentinel import SentinelPoll
from .adapters.guest_telemetry import GuestTelemetryPoll


def read_secret(path: Path) -> str:
    """Read only an explicitly configured, private, bounded regular credential file."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or not 1 <= info.st_size <= 4096:
            raise ValueError("invalid credential file")
        raw = os.read(fd, 4097)
        if len(raw) > 4096:
            raise ValueError("invalid credential file size")
        value = raw.decode("utf-8").strip()
        if not value or any(c.isspace() for c in value):
            raise ValueError("invalid credential format")
        return value
    finally:
        os.close(fd)


def proxmox_probe(store: Store, source: ProxmoxSettings, *, backups: bool = False):
    source_id = f"{source.source_id}/backups" if backups else source.source_id
    async def probe():
        try:
            secret = read_secret(source.token_file)
            client = ProxmoxClient(source.origin, source.token_id, secret,
                ca_file=str(source.ca_file) if source.ca_file else None, timeout=source.timeout,
                tls_server_name=source.tls_server_name)
        except (OSError, ValueError):
            now = utc_now()
            store.mark_source_unavailable(source_id, now)
            return Observation(State.UNKNOWN, "source_credentials_unavailable", observed_at=now)
        async with client:
            if backups:
                return await BackupPoll(store, source_id, client, source.backup_timezone, source.backup_grace_seconds,
                                        source.external_vzdump)()
            return await ProxmoxDiscovery(store, source_id, client,
                guest_fs_timeout=min(2.0, source.timeout / 4) if source.guest_filesystem_enabled else 0)()
    return probe


def build_scheduler(settings: Settings, store: Store) -> Scheduler:
    checks = []
    if (source := settings.proxmox) is not None:
        checks.append((CheckSpec(f"{source.source_id}/discovery", source.source_id,
                                source.interval, source.timeout, source.stale_after),
                       proxmox_probe(store, source)))
        if source.backup_enabled:
            checks.append((CheckSpec(f"{source.source_id}/backups", source.source_id,
                                    source.backup_interval, source.backup_timeout, source.backup_stale_after),
                           proxmox_probe(store, source, backups=True)))
    for service in settings.services:
        async def probe(config=service):
            return await probe_service(config)
        checks.append((service.spec(), probe))
    if (sentinel := settings.sentinel) is not None:
        async def poll_sentinel():
            try:
                token=read_secret(sentinel.token_file)
            except (OSError,ValueError):
                now=utc_now()
                store.mark_source_unavailable(sentinel.source_id,now)
                return Observation(State.UNKNOWN,"source_credentials_unavailable",observed_at=now)
            return await SentinelPoll(store,sentinel,token)()
        checks.append((sentinel.spec(),poll_sentinel))
    if (guest := settings.guest_telemetry) is not None:
        async def poll_guest_telemetry():
            try:
                poll=GuestTelemetryPoll(store,guest,read_secret(guest.token_file))
            except (OSError,ValueError):
                now=utc_now()
                store.mark_source_unavailable(guest.source_id,now)
                return Observation(State.UNKNOWN,"source_credentials_unavailable",observed_at=now)
            return await poll()
        checks.append((guest.spec(),poll_guest_telemetry))
    return Scheduler(settings, store, checks)
