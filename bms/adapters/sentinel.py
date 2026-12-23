"""Read-only Hub snapshot contract. The production origin must be separately authorized."""
import asyncio
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import ssl
from urllib.parse import urlsplit

import httpx
from ..models import CheckSpec, Observation, State, utc_now, validate_id


@dataclass(frozen=True, slots=True)
class SentinelSettings:
    source_id: str
    origin: str
    token_file: Path
    ca_file: Path | None = None
    interval: float = 60
    timeout: float = 10
    stale_after: float = 180
    heartbeat_max_age: float = 180
    expected_online: tuple[str, ...] = ()
    expected_offline: tuple[str, ...] = ()
    # Accepted during migration so an older config can still use Proxmox fallback.
    guest_hosts: tuple[tuple[str, str], ...] = ()
    guest_memory_max_age: float = 180
    inventory_transport: str = "legacy"

    def __post_init__(self):
        validate_id(self.source_id)
        if self.inventory_transport not in ("legacy", "mcp", "fleet"):
            raise ValueError("invalid Sentinel inventory transport")
        p=urlsplit(self.origin)
        if p.scheme!="https" or not p.hostname or p.username or p.password or p.path not in ("","/") or p.query or p.fragment:
            raise ValueError("Sentinel origin must be bare HTTPS")
        if not isinstance(self.token_file,Path) or (self.ca_file is not None and not isinstance(self.ca_file,Path)):
            raise ValueError("invalid source credential or CA path")
        if self.timeout>30 or type(self.heartbeat_max_age) not in (int,float) or not 1<=self.heartbeat_max_age<=86400:
            raise ValueError("invalid Sentinel timing")
        for name in ("expected_online","expected_offline"):
            ids=getattr(self,name)
            if not isinstance(ids,(list,tuple)) or len(ids)>1000:
                raise ValueError("invalid agent policy")
            for key in ids:
                validate_id(key)
            object.__setattr__(self,name,tuple(ids))
        if set(self.expected_online)&set(self.expected_offline):
            raise ValueError("conflicting agent policy")
        pairs = self.guest_hosts
        if isinstance(pairs, dict):
            pairs = tuple(pairs.items())
        if not isinstance(pairs, (list, tuple)) or len(pairs) > 1000:
            raise ValueError("invalid legacy guest mapping")
        for pair in pairs:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError("invalid legacy guest mapping")
            validate_id(pair[0])
            validate_id(pair[1])
        if len({key for key, _ in pairs}) != len(pairs) or len({host for _, host in pairs}) != len(pairs):
            raise ValueError("duplicate legacy guest mapping")
        object.__setattr__(self, "guest_hosts", tuple((key, host) for key, host in pairs))
        if type(self.guest_memory_max_age) not in (int, float) or not 30 <= self.guest_memory_max_age <= 3600:
            raise ValueError("invalid guest memory max age")
        self.spec()

    def spec(self):
        return CheckSpec(self.source_id,self.source_id,self.interval,self.timeout,self.stale_after)


def normalize_agents(data):
    if not isinstance(data,list) or len(data)>1000:
        raise ValueError("invalid agent list")
    result=[]
    seen=set()
    for row in data:
        if not isinstance(row,dict):
            raise ValueError("invalid agent")
        key=row.get("host_id")
        validate_id(key)
        if key in seen:
            raise ValueError("duplicate agent")
        seen.add(key)
        name=row.get("hostname") or row.get("label")
        if not isinstance(name,str) or not 1<=len(name)<=256 or any(ord(c)<32 for c in name):
            raise ValueError("invalid hostname")
        status=row.get("status")
        status=status if status in ("online","offline","reconnecting","revoked","disabled") else "unknown"
        version=row.get("agent_version")
        if not isinstance(version,str) or not re.fullmatch(r"[A-Za-z0-9.+_-]{1,100}",version):
            version=None
        heartbeat=None
        value=row.get("last_seen_at")
        if isinstance(value,str) and len(value)<=64:
            try:
                stamp=datetime.fromisoformat(value.replace("Z","+00:00"))
                if stamp.tzinfo is not None:
                    heartbeat=stamp.timestamp()
            except (ValueError,OverflowError,OSError):
                pass
        result.append(dict(host_id=key,hostname=name,actual_status=status,agent_version=version,last_seen_at=heartbeat))
    return result


def assess_agent(agent, settings, now, *, source_available=True, observed_at=None):
    actual=agent["actual_status"]
    heartbeat=agent["last_seen_at"]
    key=agent["host_id"]
    if not source_available:
        return State.UNKNOWN,"sentinel_source_unavailable"
    if observed_at is None or not 0<=now-observed_at<settings.stale_after:
        return State.STALE,"sentinel_snapshot_stale"
    if actual in ("revoked", "disabled"):
        return State.EXPECTED_OFFLINE,"agent_revoked" if actual == "revoked" else "agent_disabled"
    if key in settings.expected_offline:
        if actual=="offline":
            return State.EXPECTED_OFFLINE,"expected_offline"
        if actual=="online":
            if heartbeat is None or not 0<=now-heartbeat<settings.heartbeat_max_age:
                return State.STALE,"agent_heartbeat_stale"
            return State.WARNING,"agent_unexpected_online"
        return State.UNKNOWN,"agent_state_unknown"
    if key not in settings.expected_online:
        return State.UNKNOWN,"policy_pending"
    if actual=="offline":
        return State.CRITICAL,"agent_offline"
    if actual!="online":
        return State.UNKNOWN,"agent_state_unknown"
    if heartbeat is None or not 0<=now-heartbeat<settings.heartbeat_max_age:
        return State.STALE,"agent_heartbeat_stale"
    return State.OK,"agent_online"


class SentinelPoll:
    def __init__(self,store,settings,token,*,transport=None):
        self.store,self.settings,self.token,self.transport=store,settings,token,transport

    async def _read(self,client,path):
        async with client.stream("GET",path) as response:
            if response.status_code!=200:
                raise ValueError("source_http_error")
            data=bytearray()
            async for chunk in response.aiter_bytes():
                if len(data)+len(chunk)>2*1024*1024:
                    raise ValueError("source_response_too_large")
                data.extend(chunk)
            return json.loads(data)

    async def __call__(self):
        cfg=self.settings
        hub_ok=False
        fleet = cfg.inventory_transport == "fleet"
        if (fleet and not re.fullmatch(r"bms_fleet_[A-Za-z0-9_-]{43}", self.token)) or (
            not fleet and self.token.lower().startswith("bms_")
        ):
            now = utc_now()
            self.store.mark_source_unavailable(cfg.source_id, now)
            return Observation(State.UNKNOWN, "source_credentials_unavailable", observed_at=now)
        try:
            context=ssl.create_default_context(cafile=str(cfg.ca_file) if cfg.ca_file else None)
            async with httpx.AsyncClient(base_url=cfg.origin.rstrip("/"),verify=context,trust_env=False,
                    follow_redirects=False,timeout=cfg.timeout,transport=self.transport,
                    headers={"Authorization":"Bearer "+self.token}) as client:
                if fleet:
                    agents = normalize_agents(await self._read(client, "/api/bms/v1/fleet"))
                    hub_ok = True
                elif cfg.inventory_transport == "mcp":
                    from .sentinel_mcp import list_hosts
                    agents=normalize_agents(await list_hosts(client))
                    hub_ok=True
                else:
                    health=await self._read(client,"/healthz")
                    if not isinstance(health,dict) or health.get("ok") is not True or health.get("service")!="sentinel-bs-hub":
                        raise ValueError("health_contract")
                    hub_ok=True
                    agents=normalize_agents(await self._read(client,"/api/hosts"))
            now=utc_now()
            self.store.apply_agent_snapshot(cfg.source_id,agents,now)
            return Observation(State.OK,"sentinel_snapshot_received",{"agents":len(agents)},now)
        except asyncio.CancelledError:
            self.store.mark_source_unavailable(cfg.source_id,utc_now())
            raise
        except (OSError,ValueError,httpx.HTTPError):
            now=utc_now()
            self.store.mark_source_unavailable(cfg.source_id,now)
            # An inaccessible inventory endpoint does not prove a Hub outage.
            return Observation(State.UNKNOWN,"sentinel_inventory_unavailable" if hub_ok else "sentinel_source_unavailable",observed_at=now)
