"""Guest RAM from the scoped Sentinel BS telemetry API (GET /api/bms/v1/hosts/{host_id}/telemetry).

Independent of the fleet-health source ([sentinel]): own origin, own bearer (`bms_` + 43 base64url),
own check. The bearer is sent only to this route, only over verified HTTPS, never follows redirects
and never appears in logs, reasons or stored data. Read-only (GET)."""
import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import re
import ssl
from urllib.parse import urlsplit

import httpx
from ..guest_memory import guest_reading, telemetry_memory
from ..models import CheckSpec, Observation, State, utc_now, validate_id

TOKEN_FORMAT = re.compile(r"bms_[A-Za-z0-9_-]{43}")
HOST_ID_FORMAT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
FIELDS = ("memory_total_bytes", "memory_available_bytes", "os_name", "telemetry_updated_at")
MAX_BODY = 4096


@dataclass(frozen=True, slots=True)
class GuestTelemetrySettings:
    source_id: str
    origin: str
    token_file: Path
    ca_file: Path | None = None
    interval: float = 60
    timeout: float = 10
    stale_after: float = 180
    # Proxmox object id (e.g. "env/qemu/101") -> Sentinel host UUID inside that guest. Explicit, 1:1.
    guest_hosts: tuple[tuple[str, str], ...] = ()
    guest_memory_max_age: float = 180

    def __post_init__(self):
        validate_id(self.source_id)
        p = urlsplit(self.origin)
        if (p.scheme != "https" or not p.hostname or p.username is not None
                or p.path not in ("", "/") or p.query or p.fragment
                or any(c.isspace() or c in "\\?#" for c in self.origin)
                or p.port == 0):
            raise ValueError("guest telemetry origin must be bare HTTPS")
        if not isinstance(self.token_file, Path) or (self.ca_file is not None and not isinstance(self.ca_file, Path)):
            raise ValueError("invalid source credential or CA path")
        if type(self.timeout) not in (int, float) or not 0 < self.timeout <= 30:
            raise ValueError("invalid guest telemetry timing")
        pairs = self.guest_hosts
        if isinstance(pairs, dict):
            pairs = tuple(pairs.items())
        if not isinstance(pairs, (list, tuple)) or len(pairs) > 256:
            raise ValueError("invalid guest host mapping")
        pairs = tuple(tuple(x) for x in pairs)
        for pair in pairs:
            if len(pair) != 2:
                raise ValueError("invalid guest host mapping")
            validate_id(pair[0])
            if not isinstance(pair[1], str) or not HOST_ID_FORMAT.fullmatch(pair[1]):
                raise ValueError("guest host id must be a lowercase UUID")
        if len({k for k, _ in pairs}) != len(pairs) or len({v for _, v in pairs}) != len(pairs):
            raise ValueError("duplicate guest host mapping")
        object.__setattr__(self, "guest_hosts", pairs)
        if type(self.guest_memory_max_age) not in (int, float) or not 30 <= self.guest_memory_max_age <= 3600:
            raise ValueError("invalid guest memory max age")
        self.spec()

    def spec(self):
        return CheckSpec(self.source_id, self.source_id, self.interval, self.timeout, self.stale_after)


def parse_telemetry(body):
    """Hub body -> normalized memory block (see guest_memory.telemetry_memory) or None for no usable
    memory (null values). Raises ValueError for a malformed body: not an object, a missing contract
    field, or a wrong type. Unknown extra keys are ignored and never read."""
    if not isinstance(body, dict) or any(k not in body for k in FIELDS):
        raise ValueError("telemetry_contract")
    for key in FIELDS[:2]:
        if body[key] is not None and type(body[key]) is not int:
            raise ValueError("telemetry_contract")
    for key in FIELDS[2:]:
        if body[key] is not None and not isinstance(body[key], str):
            raise ValueError("telemetry_contract")
    return telemetry_memory({"telemetry": {k: body[k] for k in FIELDS[:3]}, "telemetry_updated_at": body["telemetry_updated_at"]})


class GuestTelemetryPoll:
    def __init__(self, store, settings, token, *, transport=None):
        if not isinstance(token, str) or not TOKEN_FORMAT.fullmatch(token):
            raise ValueError("invalid telemetry credential")
        self.store, self.settings, self.token, self.transport = store, settings, token, transport

    async def _get(self, client, host_id):
        """(status, body|None). Redirects are not followed; non-200 bodies are never read."""
        async with client.stream("GET", f"/api/bms/v1/hosts/{host_id}/telemetry") as response:
            if response.status_code != 200:
                return response.status_code, None
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > MAX_BODY:
                    raise ValueError("source_response_too_large")
                data.extend(chunk)
        return 200, json.loads(data)

    async def __call__(self):
        cfg = self.settings
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            if cfg.ca_file is None:
                context.load_default_certs()
            else:
                context.load_verify_locations(cafile=str(cfg.ca_file))
            rows, missing, malformed, errors, unauthorized = [], 0, 0, 0, False
            async with httpx.AsyncClient(base_url=cfg.origin.rstrip("/"), verify=context, trust_env=False,
                                         follow_redirects=False, timeout=cfg.timeout, transport=self.transport,
                                         headers={"Authorization": "Bearer " + self.token}) as client:
                for object_id, host_id in cfg.guest_hosts:
                    try:
                        status, body = await self._get(client, host_id)
                        if status in (401, 403):
                            unauthorized = True
                            break  # stop sending the credential
                        if status == 404:
                            missing += 1
                        elif status != 200:
                            errors += 1  # includes redirects
                        else:
                            memory = parse_telemetry(body)
                            if memory is None:
                                missing += 1
                            else:
                                rows.append(dict(host_id=host_id, object_id=object_id, memory=memory))
                    except (ValueError, httpx.HTTPStatusError, httpx.DecodingError):
                        malformed += 1
            now = utc_now()
            counts = {"hosts": len(cfg.guest_hosts), "received": len(rows), "missing": missing,
                      "malformed": malformed, "errors": errors}
            if unauthorized:
                self.store.mark_source_unavailable(cfg.source_id, now)
                return Observation(State.UNKNOWN, "guest_telemetry_unauthorized", counts, now)
            if cfg.guest_hosts and not rows and errors + malformed == len(cfg.guest_hosts):
                self.store.mark_source_unavailable(cfg.source_id, now)
                return Observation(State.UNKNOWN, "guest_telemetry_unavailable", counts, now)
            self.store.apply_agent_snapshot(cfg.source_id, rows, now)
            if cfg.guest_hosts and not rows:
                return Observation(State.UNKNOWN, "guest_telemetry_missing", counts, now)
            # Samples for the 24 h strip: only fresh Linux measurements (same rule as the live view).
            self.store.append_object_samples("guest_memory", guest_memory_samples(rows, cfg, now))
            return Observation(State.OK if not errors and not malformed else State.WARNING,
                               "guest_telemetry_received" if not errors and not malformed else "guest_telemetry_partial", counts, now)
        except asyncio.CancelledError:
            self.store.mark_source_unavailable(cfg.source_id, utc_now())
            raise
        except (OSError, ValueError, httpx.HTTPError):
            now = utc_now()
            self.store.mark_source_unavailable(cfg.source_id, now)
            return Observation(State.UNKNOWN, "guest_telemetry_unavailable", observed_at=now)


def guest_memory_samples(rows, settings, now):
    """[(object_id, measured_at, pressure %, swap %)] for mapped guests with a fresh Linux measurement."""
    by_host = {a["host_id"]: a for a in rows}
    out = []
    for object_id, host_id in settings.guest_hosts:
        agent = by_host.get(host_id)
        reading, _ = guest_reading(dict(agent, source_available=True, observed_at=now) if agent else None, now,
                                   settings.guest_memory_max_age)
        if reading is not None:
            out.append((object_id, reading.measured_at, reading.pressure, reading.swap))
    return out
