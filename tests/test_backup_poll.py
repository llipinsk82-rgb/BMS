import asyncio
from datetime import datetime, timezone
import httpx
from bms.adapters.backup_inventory import BackupTarget
from bms.adapters.proxmox import ProxmoxClient
from bms.backup_poll import BackupPoll, evaluate_target
from bms.config import ProxmoxSettings, Settings
from bms.models import CheckSpec, State
from bms.runtime import build_scheduler
from bms.storage import Store


def test_independent_evidence_and_grace():
    target = BackupTarget('fixture-job', 731, 'fixture-node', 'fixture-storage', '01:00', True)
    due = datetime(2026, 12, 17, 1, tzinfo=timezone.utc).timestamp()
    now = due + 3600
    archive = [dict(vmid=731, volid='fixture-storage:backup/fixture.tar', ctime=due+20)]
    task = dict(type='vzdump', id='731', job_id='fixture-job', storage='fixture-storage',
                node='fixture-node', endtime=due+30, status='OK')
    def assess(catalog=archive, tasks=None, timestamp=now, zone='UTC'):
        return evaluate_target(target, catalog, tasks, now=timestamp, timezone=zone, grace=1800)
    assert assess(tasks=[task])['state'] == State.OK
    assert assess(tasks=[task])['restore'] == 'NOT_VERIFIED'
    assert assess()['reason'] == 'backup_task_attribution_unknown'
    assert assess(tasks=[dict(task, job_id='other')])['state'] == State.UNKNOWN
    assert assess(catalog=None)['reason'] == 'backup_catalog_unavailable'
    assert assess(catalog=[])['reason'] == 'backup_archive_missing'
    assert assess(catalog=[], timestamp=due+60)['state'] == State.UNKNOWN
    assert assess(tasks=[dict(task, status='ERROR')])['reason'] == 'backup_job_failed'
    assert assess(tasks=[task, dict(task,status='ERROR')])['state'] == State.UNKNOWN
    assert assess(zone=None)['reason'] == 'backup_schedule_unknown'
    running = dict(task, endtime=None, starttime=due+10, status='running')
    assert assess(catalog=[], tasks=[running], timestamp=due+60)['reason'] == 'backup_running'
    assert assess(catalog=[], tasks=[running])['reason'] == 'backup_overdue'


def test_backup_poll_and_persist_source_loss(tmp_path, monkeypatch):
    fixed_now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc).timestamp()
    times = iter([fixed_now, fixed_now+1])
    monkeypatch.setattr("bms.backup_poll.utc_now", lambda: next(times))
    async def run():
        store = Store(tmp_path/'db.sqlite')
        spec = CheckSpec('fixture/backups','fixture',300,30,900)
        store.register(spec)
        fail = False
        now = fixed_now
        def handler(request):
            path = request.url.path
            if path.endswith('/cluster/backup'):
                if fail: return httpx.Response(503)
                return httpx.Response(200,json={'data':[
                    dict(id='fixture-job',vmid='731',node='fixture-node',storage='fixture-storage',schedule='00:00',enabled=1),
                    dict(id='dynamic',vmid='732',all=1,node='fixture-node',storage='fixture-storage',schedule='00:00',enabled=1)]})
            if path.endswith('/tasks'):
                return httpx.Response(200,json={'data':[dict(type='vzdump',id='731',status='OK',endtime=now-1)]})
            if path.endswith('/access/permissions'):
                return httpx.Response(200,json={'data':{'/':{'Datastore.AllocateSpace':1,'VM.Backup':1}}})
            return httpx.Response(200,json={'data':[dict(vmid=731,volid='fixture-storage:backup/fixture.tar',ctime=now-2)]})
        async with ProxmoxClient('https://fixture.invalid','fixture@pve!monitor','dummy',transport=httpx.MockTransport(handler)) as client:
            probe = BackupPoll(store,'fixture/backups',client,'UTC',3600)
            obs = await probe()
            assert obs.state == State.UNKNOWN and obs.metrics['targets'] == 2
            rows = store.backups('fixture/backups',now=now)
            assert rows[0]['reason']=='backup_selector_unknown'
            assert rows[1]['job_outcome']=='UNKNOWN' and rows[1]['archive']=='PRESENT'
            assert rows[1]['restore']=='NOT_VERIFIED'
            assert store.backups('fixture/backups',now=now+1000)[1]['state']=='STALE'
            fail = True
            assert (await probe()).reason=='backup_source_unavailable'
        rows = Store(store.path).backups('fixture/backups',now=now+1)
        assert len(rows)==2 and all(row['state']=='UNKNOWN' and not row['source_available'] for row in rows)
        assert rows[1]['last_reason']=='backup_task_attribution_unknown'
        assert rows[1]['archive']=='UNKNOWN' and rows[1]['last_archive']=='PRESENT'
    asyncio.run(run())


def test_scheduler_backup_opt_in_and_missing_credentials(tmp_path):
    source=ProxmoxSettings('fixture','https://fixture.invalid','fixture@pve!bms',tmp_path/'missing',backup_enabled=True)
    settings=Settings(tmp_path/'db.sqlite',proxmox=source)
    store=Store(settings.database)
    scheduler=build_scheduler(settings,store)
    assert set(scheduler.checks)=={'fixture/discovery','fixture/backups'}
    spec,probe=scheduler.checks['fixture/backups']
    asyncio.run(scheduler._execute(spec,probe))
    assert store.current(spec.check_id)['reason']=='source_credentials_unavailable'
    assert not store.backups('fixture/backups')
