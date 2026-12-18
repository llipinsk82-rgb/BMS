"""Read-only Proxmox data contracts based on inventory evidence; no administrative actions."""
from dataclasses import dataclass
import json
import math
import re
import ssl
from urllib.parse import quote, urlsplit
import httpx
from ..inventory import InventoryObject
from ..models import validate_id


TASK_LIMIT = 100
_UPID = re.compile(r"UPID:[A-Za-z0-9.-]{1,63}:[0-9A-Fa-f]{8}:[0-9A-Fa-f]{8,16}:[0-9A-Fa-f]{8}:[a-z0-9]{1,32}:[A-Za-z0-9._-]{0,64}:[A-Za-z0-9._@!-]{1,128}:")


class SourceUnavailable(RuntimeError):
    """Sanitized source failure, independent of raw HTTP exceptions or credentials."""


def _number(value):
    return value if type(value) in (float, int) and math.isfinite(value) and value >= 0 else None


def _ratio(value):
    n = _number(value)
    return n * 100 if n is not None and n <= 1 else None


def root_filesystem_metrics(data):
    """The Unix root mount only; other or ambiguous filesystems remain unknown."""
    if not isinstance(data, dict) or not isinstance(rows := data.get("result"), list) or len(rows) > 1024:
        return None, None
    roots = [row for row in rows if isinstance(row, dict) and row.get("mountpoint") == "/"]
    if len(roots) != 1:
        return None, None
    used = _number(roots[0].get("used-bytes"))
    total = _number(roots[0].get("total-bytes"))
    if type(used) is not int or type(total) is not int or not 0 <= used <= total or total == 0:
        return None, None
    return used, total


def _segment(value):
    if not isinstance(value,str) or not value or '/' in value or ':' in value or value in ('.','..'):
        raise ValueError('invalid source identity segment')
    validate_id(value)
    return value


@dataclass(frozen=True, slots=True)
class Machine:
    identity: InventoryObject
    node: str
    actual_state: str
    metrics: dict[str, int | float | None]


def machines_from_resources(environment: str, records: list) -> list[Machine]:
    """Validate the complete resource snapshot before discovery reconciliation."""
    _segment(environment)
    if not isinstance(records,list) or len(records)>10000:
        raise ValueError('invalid resource list')
    result = []
    for row in records:
        if not isinstance(row,dict) or not isinstance(row.get('type'),str):
            raise ValueError('invalid resource row')
        kind = row['type']
        if kind not in ('node','qemu','lxc','storage'):
            continue
        node = _segment(row.get('node'))
        if kind in ('qemu','lxc'):
            vmid=row.get('vmid')
            if type(vmid) is not int or not 100<=vmid<=999999999:
                raise ValueError('invalid VMID')
            key=f'{environment}/{kind}/{vmid}'
            name=row.get('name') or str(vmid)
        elif kind=='storage':
            name=_segment(row.get('storage'))
            key=f'{environment}/storage/{node}/{name}'
        else:
            name=node
            key=f'{environment}/node/{node}'
        identity=InventoryObject(key,kind,name)
        raw=row.get('status')
        actual=raw if raw in ('running','stopped','online','offline','available','unavailable') else 'unknown'
        metrics={
            'cpu_percent':_ratio(row.get('cpu')),
            'memory_used_bytes':_number(row.get('mem')),
            'memory_capacity_bytes':_number(row.get('maxmem')),
            'uptime_seconds':_number(row.get('uptime')),
            'virtual_disk_capacity_bytes':_number(row.get('maxdisk')) if kind in ('qemu','lxc') else None,
            'filesystem_used_bytes':None if kind=='qemu' else _number(row.get('disk')),
            'filesystem_capacity_bytes':None if kind=='qemu' else _number(row.get('maxdisk')),
        }
        if kind in ('qemu','lxc') and actual!='running':
            # A guest that is not running has no usage reading; Proxmox reports 0, which is not 0 %.
            metrics.update(cpu_percent=None,memory_used_bytes=None,filesystem_used_bytes=None,uptime_seconds=None)
        result.append(Machine(identity,node,actual,metrics))
    if len({x.identity.object_id for x in result})!=len(result):
        raise ValueError('duplicate resource ID')
    return result


class ProxmoxClient:
    """Fixed HTTPS origin, explicit CA trust, bounded GET responses and no redirects."""
    def __init__(self, origin: str, token_id: str, token_secret: str, *,
                 ca_file: str | None = None, timeout: float = 5, transport=None,
                 tls_server_name: str | None = None):
        p=urlsplit(origin)
        if p.scheme!='https' or not p.hostname or p.username or p.password or p.path not in ('','/') or p.query or p.fragment:
            raise ValueError('Proxmox origin must be a bare HTTPS origin')
        if not token_id or not token_secret or any(c in token_id+token_secret for c in '\r\n'):
            raise ValueError('invalid token credentials')
        if type(timeout) not in (float,int) or not 0<timeout<=30:
            raise ValueError('invalid timeout')
        if tls_server_name is not None and (not isinstance(tls_server_name,str) or not tls_server_name
                or any(c.isspace() or c in '/:@' for c in tls_server_name)):
            raise ValueError('invalid TLS server name')
        # SNI and certificate hostname check use this name; verification is never disabled.
        self._extensions={'sni_hostname':tls_server_name} if tls_server_name else {}
        context=ssl.create_default_context(cafile=ca_file)
        self._client=httpx.AsyncClient(base_url=origin.rstrip('/')+'/api2/json/',
            headers={'Authorization':f'PVEAPIToken={token_id}={token_secret}'},verify=context,
            timeout=timeout,follow_redirects=False,trust_env=False,transport=transport)

    async def __aenter__(self): return self

    async def __aexit__(self,*args): await self._client.aclose()

    async def _get(self,path,params=None):
        try:
            async with self._client.stream('GET',path,params=params,extensions=self._extensions) as response:
                if response.status_code!=200:
                    raise SourceUnavailable('source_http_error')
                buf=bytearray()
                async for chunk in response.aiter_bytes():
                    if len(buf)+len(chunk)>4*1024*1024:
                        raise SourceUnavailable('source_response_too_large')
                    buf.extend(chunk)
                body=json.loads(buf)
                if not isinstance(body,dict) or 'data' not in body:
                    raise SourceUnavailable('source_contract_error')
                return body['data']
        except SourceUnavailable:
            raise
        except (httpx.HTTPError,ValueError,UnicodeError):
            raise SourceUnavailable('source_read_failed') from None

    async def resources(self): return await self._get('cluster/resources')
    async def backup_jobs(self): return await self._get('cluster/backup')
    async def backup_tasks(self,node: str):
        return await self._get(f'nodes/{_segment(node)}/tasks',{'typefilter':'vzdump','limit':TASK_LIMIT})

    async def permissions(self):
        """Effective privileges of this token (read-only introspection)."""
        return await self._get('access/permissions')

    async def task_log_head(self,node: str,upid: str):
        """First log line of one task (Sys.Audit); identifies the vzdump command a scheduler ran."""
        if not isinstance(upid,str) or not _UPID.fullmatch(upid):
            raise ValueError('invalid task identifier')
        rows=await self._get(f'nodes/{_segment(node)}/tasks/{quote(upid,safe="")}/log',{'start':0,'limit':1})
        if not isinstance(rows,list) or not rows or not isinstance(rows[0],dict) or not isinstance(rows[0].get('t'),str):
            raise SourceUnavailable('source_contract_error')
        return rows[0]['t'][:4096]
    async def backup_catalog(self,node: str,storage: str):
        return await self._get(f'nodes/{_segment(node)}/storage/{_segment(storage)}/content',{'content':'backup'})

    async def guest_filesystems(self, node: str, vmid: int):
        if type(vmid) is not int or not 100 <= vmid <= 999999999:
            raise ValueError("invalid VMID")
        return await self._get(f"nodes/{_segment(node)}/qemu/{vmid}/agent/get-fsinfo")


def has_privilege(permissions, path: str, privilege: str) -> bool:
    """Privilege on a path from /access/permissions; the most specific listed ancestor decides."""
    if not isinstance(permissions, dict):
        return False
    parts = path.strip('/').split('/') if path.strip('/') else []
    for depth in range(len(parts), -1, -1):
        entry = permissions.get('/' + '/'.join(parts[:depth]))
        if isinstance(entry, dict):
            return entry.get(privilege) in (1, True)
    return False
