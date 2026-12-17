import asyncio
import httpx
import pytest
from bms.adapters.proxmox import ProxmoxClient, SourceUnavailable, machines_from_resources
from bms.backups import assess_backup
from bms.models import State


def test_resource_normalization():
    rows=[{'type':'qemu','node':'fixture-node','vmid':731,'name':'fixture-vm','status':'running','disk':0,'maxdisk':21474836480,'cpu':.12},
          {'type':'lxc','node':'fixture-node','vmid':732,'name':'fixture-ct','status':'running','disk':4,'maxdisk':10},
          {'type':'storage','node':'fixture-node','storage':'local','status':'available','disk':5,'maxdisk':20}]
    vm,ct,storage=machines_from_resources('pve',rows)
    assert vm.identity.object_id=='pve/qemu/731' and vm.metrics['filesystem_used_bytes'] is None
    assert vm.metrics['virtual_disk_capacity_bytes']==21474836480 and vm.metrics['cpu_percent']==12
    assert ct.metrics['filesystem_used_bytes']==4 and storage.metrics['filesystem_capacity_bytes']==20
    rows[0]['node']='newnode';rows[0]['name']='renamed'
    assert machines_from_resources('pve',rows)[0].identity.object_id==vm.identity.object_id
    with pytest.raises(ValueError): machines_from_resources('pve',rows+rows)
    with pytest.raises(ValueError): machines_from_resources('pve',[{}])


def test_client_read_only_and_error_redaction():
    async def run():
        requests=[]
        def handler(request):
            requests.append(request)
            if request.url.path.endswith('/cluster/resources'): return httpx.Response(200,json={'data':[]})
            if request.url.path.endswith('/cluster/backup'): return httpx.Response(302,headers={'Location':'https://external.invalid/'})
            return httpx.Response(403,text='token-do-not-leak')
        async with ProxmoxClient('https://pve.invalid:8006','user@pve!bms','dummy-secret',transport=httpx.MockTransport(handler)) as client:
            assert await client.resources()==[]
            with pytest.raises(SourceUnavailable,match='source_http_error'): await client.backup_jobs()
            with pytest.raises(SourceUnavailable,match='source_http_error'): await client.backup_tasks('fixture-node')
            with pytest.raises(ValueError): await client.backup_catalog('../bad','local')
        assert len(requests)==3 and all(r.method=='GET' and r.url.host=='pve.invalid' for r in requests)
        assert requests[0].url.path=='/api2/json/cluster/resources'
        assert requests[0].headers['Authorization']=='PVEAPIToken=user@pve!bms=dummy-secret'
    asyncio.run(run())
    with pytest.raises(ValueError): ProxmoxClient('http://pve.invalid','u','t')
    with pytest.raises(ValueError): ProxmoxClient('https://u:p@pve.invalid','u','t')


def test_client_malformed_and_oversized_response():
    async def run():
        for response,reason in [(httpx.Response(200,json={'wrong':1}),'source_contract_error'),(httpx.Response(200,content=b'x'*(4*1024*1024+1)),'source_response_too_large')]:
            async with ProxmoxClient('https://pve.invalid','u','t',transport=httpx.MockTransport(lambda req:response)) as c:
                with pytest.raises(SourceUnavailable,match=reason): await c.resources()
    asyncio.run(run())


def backup(**kw):
    args=dict(now=200,source_available=True,enabled=True,last_attempt_outcome='OK',last_success_at=160,latest_archive_at=160,due_at=150,grace_seconds=10)
    args.update(kw);return assess_backup(**args)


def test_backup_success_does_not_certify_restore():
    b=backup();assert b.state==State.OK and b.integrity==b.restore=='NOT_VERIFIED'
    assert backup(integrity='FAIL').state==State.CRITICAL
    assert backup(restore='FAIL').state==State.CRITICAL
    assert backup(integrity='PASS',restore='PASS').restore=='PASS'


@pytest.mark.parametrize('changes,state,reason',[
    ({'source_available':False},State.UNKNOWN,'source_unavailable'),
    ({'enabled':False},State.EXPECTED_OFFLINE,'backup_disabled'),
    ({'last_attempt_outcome':'FAILED'},State.CRITICAL,'backup_job_failed'),
    ({'latest_archive_at':None},State.CRITICAL,'backup_archive_missing'),
    ({'latest_archive_at':140},State.CRITICAL,'backup_archive_outdated'),
    ({'last_success_at':None},State.CRITICAL,'backup_missed'),
    ({'last_attempt_outcome':'RUNNING','last_success_at':140},State.CRITICAL,'backup_overdue'),
    ({'last_attempt_outcome':'RUNNING','due_at':195},State.UNKNOWN,'backup_running'),
    ({'due_at':None},State.UNKNOWN,'backup_schedule_unknown'),
    ({'last_success_at':201},State.UNKNOWN,'backup_timestamp_invalid')])
def test_backup_states(changes,state,reason):
    b=backup(**changes);assert b.state==state and b.reason==reason


def test_discovery_persists_snapshot_and_preserves_last_on_failure(tmp_path):
    from bms.discovery import ProxmoxDiscovery
    from bms.storage import Store
    from bms.models import CheckSpec
    from bms.scheduler import Scheduler
    from bms.config import Settings
    async def run():
        store=Store(tmp_path/'db.sqlite')
        responses=[httpx.Response(200,json={'data':[{'type':'qemu','node':'fixture-node','vmid':731,'name':'vm','status':'running','cpu':.12,'disk':0,'maxdisk':100}]}),httpx.Response(503)]
        async with ProxmoxClient('https://pve.invalid','u','t',transport=httpx.MockTransport(lambda r:responses.pop(0))) as c:
            probe=ProxmoxDiscovery(store,'pve',c)
            spec=CheckSpec('pve/discovery','pve',60,5,90)
            scheduler=Scheduler(Settings(store.path),store,[(spec,probe)])
            await scheduler._execute(spec,probe)
            row=store.inventory('pve')[0]
            assert row['metrics']['cpu_percent']==12 and row['metrics']['filesystem_used_bytes'] is None
            assert row['actual_state']=='running' and row['source_available'] and row['expected_state']=='pending'
            assert store.current(spec.check_id)['state']=='OK'
            store.set_expected_state(row['object_id'],'running')
            await scheduler._execute(spec,probe)
            row=store.inventory('pve')[0]
            assert row['actual_state']=='running' and not row['source_available'] and row['expected_state']=='running'
            assert store.current(spec.check_id)['state']=='UNKNOWN'
    asyncio.run(run())


def test_stopped_guest_usage_is_unknown_not_zero():
    # Proxmox reports cpu/mem/disk 0 for stopped guests; that is no reading, not 0 %.
    rows=[{'type':'lxc','node':'fixture-node','vmid':734,'name':'fixture-off','status':'stopped','cpu':0,'mem':0,'maxmem':1024,'disk':0,'maxdisk':4096,'uptime':0},
          {'type':'qemu','node':'fixture-node','vmid':735,'name':'fixture-vm-off','status':'stopped','cpu':0,'mem':0,'maxmem':2048,'disk':0,'maxdisk':8192,'uptime':0},
          {'type':'lxc','node':'fixture-node','vmid':736,'name':'fixture-on','status':'running','cpu':0,'mem':10,'maxmem':1024,'disk':20,'maxdisk':4096,'uptime':5}]
    off,vm,on=machines_from_resources('pve',rows)
    for m in (off,vm):
        assert m.metrics['cpu_percent'] is None and m.metrics['memory_used_bytes'] is None
        assert m.metrics['filesystem_used_bytes'] is None
    assert off.metrics['memory_capacity_bytes']==1024 and off.metrics['filesystem_capacity_bytes']==4096
    assert vm.metrics['virtual_disk_capacity_bytes']==8192
    assert on.metrics['cpu_percent']==0 and on.metrics['memory_used_bytes']==10 and on.metrics['filesystem_used_bytes']==20
