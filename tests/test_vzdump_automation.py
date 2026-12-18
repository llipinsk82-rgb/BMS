"""Automation evidence from Proxmox vzdump task history (read-only, synthetic fixtures)."""
import asyncio
from datetime import datetime, timezone
import httpx
import pytest
from bms.adapters.backup_inventory import BackupTarget, scheduled_run_matches, vzdump_command
from bms.adapters.proxmox import ProxmoxClient
from bms.automation import vzdump_plan_state
from bms.backup_poll import BackupPoll
from bms.config import ProxmoxSettings, Settings
from bms.models import CheckSpec, State
from bms.panel import get_automation, get_backups, page
from bms.storage import Store

DUE = datetime(2026, 12, 17, 3, 45, tzinfo=timezone.utc).timestamp()
SCHEDULED = ("INFO: starting new backup job: vzdump 731 --prune-backups 'keep-last=1' --notes-template "
             "'fixture {{guestname}} CT{{vmid}} on {{node}}' --node fixture-node --mode suspend --quiet 1 "
             "--compress zstd --storage fixture-storage")
MANUAL = "INFO: starting new backup job: vzdump 731 732 --mode snapshot --storage fixture-storage --compress zstd"


def test_vzdump_command_parsing():
    guests, options = vzdump_command(SCHEDULED)
    assert guests == frozenset({731}) and options['storage'] == 'fixture-storage'
    assert options['node'] == 'fixture-node' and options['notes-template'].startswith('fixture ')
    assert vzdump_command(MANUAL)[0] == frozenset({731, 732}) and 'node' not in vzdump_command(MANUAL)[1]
    for bad in (None, '', 'INFO: Starting Backup of VM 731 (lxc)', 'INFO: starting new backup job: vzdump --storage x',
                "INFO: starting new backup job: vzdump 731 --storage 'unterminated", 'INFO: starting new backup job: vzdump 731 731',
                'INFO: starting new backup job: vzdump 731 --storage a --storage b', 'INFO: starting new backup job: vzdump 731 --quiet'):
        assert vzdump_command(bad) is None


def test_scheduled_run_needs_guest_set_storage_and_node():
    target = BackupTarget('fixture-job', 731, 'fixture-node', 'fixture-storage', '03:45', True)
    assert scheduled_run_matches(target, frozenset({731}), vzdump_command(SCHEDULED))
    assert not scheduled_run_matches(target, frozenset({731}), vzdump_command(MANUAL))
    assert not scheduled_run_matches(target, frozenset({731}), vzdump_command(SCHEDULED.replace('fixture-storage', 'other')))
    assert not scheduled_run_matches(target, frozenset({731}), vzdump_command(SCHEDULED.replace('--node fixture-node ', '')))
    assert not scheduled_run_matches(target, frozenset({731}), None)


def run(status='OK', start=DUE + 4, end=DUE + 240):
    return dict(starttime=start, endtime=end, status=status)


@pytest.mark.parametrize('kwargs,expected', [
    (dict(runs=[run()], now=DUE + 600), (State.OK, 'automation_completed')),
    (dict(runs=[run('job errors')], now=DUE + 600), (State.CRITICAL, 'automation_failed')),
    (dict(runs=[], now=DUE + 7200), (State.CRITICAL, 'automation_missed')),
    (dict(runs=[], now=DUE + 60), (State.UNKNOWN, 'automation_completion_pending')),
    (dict(runs=[], now=DUE + 7200, history_complete=False), (State.UNKNOWN, 'automation_history_incomplete')),
    (dict(runs=[run('RUNNING', end=None)], now=DUE + 60), (State.UNKNOWN, 'automation_running')),
    (dict(runs=[run('RUNNING', end=None)], now=DUE + 7200), (State.CRITICAL, 'automation_overdue')),
    (dict(runs=[run('WARNINGS: 1')], now=DUE + 600), (State.UNKNOWN, 'automation_outcome_unknown')),
    (dict(runs=[run('job errors'), run('OK', start=DUE + 300, end=DUE + 400)], now=DUE + 600), (State.OK, 'automation_completed')),
    (dict(runs=[], now=DUE + 7200, enabled=False), (State.EXPECTED_OFFLINE, 'automation_disabled')),
    (dict(runs=[], now=DUE + 7200, due_at=None), (State.UNKNOWN, 'automation_schedule_unknown')),
])
def test_plan_states(kwargs, expected):
    args = dict(enabled=True, due_at=DUE, history_complete=True, grace=3600)
    args.update(kwargs)
    obs = vzdump_plan_state(**args)
    assert (obs.state, obs.reason) == expected


FULL = {'/': {'Datastore.Audit': 1, 'Datastore.AllocateSpace': 1, 'VM.Audit': 1, 'VM.Backup': 1}}


def poll(tmp_path, tasks, logs, *, now, jobs=None, catalog=None, permissions=FULL, external=()):
    requests = []
    def handler(request):
        path = request.url.path
        requests.append((request.method, path))
        if path.endswith('/cluster/backup'):
            return httpx.Response(200, json={'data': jobs if jobs is not None else [
                dict(id='fixture-job', vmid='731', node='fixture-node', storage='fixture-storage', schedule='03:45', enabled=1),
                dict(id='fixture-off', vmid='732', node='fixture-node', storage='fixture-storage', schedule='03:45', enabled=0)]})
        if path.endswith('/tasks'):
            return httpx.Response(200, json={'data': tasks})
        if path.endswith('/access/permissions'):
            return httpx.Response(200, json={'data': permissions}) if permissions is not None else httpx.Response(500)
        if path.endswith('/log'):
            upid = path.split('/tasks/', 1)[1][:-len('/log')]
            if upid not in logs: return httpx.Response(500)
            return httpx.Response(200, json={'data': [dict(n=1, t=logs[upid])]})
        return httpx.Response(200, json={'data': catalog if catalog is not None else [
            dict(vmid=731, volid='fixture-storage:backup/fixture.tar', ctime=DUE + 200)]})
    store = Store(tmp_path / 'db.sqlite')
    store.register(CheckSpec('fixture/backups', 'fixture', 300, 30, 900))
    async def go():
        import bms.backup_poll as module
        original = module.utc_now
        module.utc_now = lambda: now
        try:
            async with ProxmoxClient('https://fixture.invalid', 'fixture@pve!monitor', 'dummy',
                                     transport=httpx.MockTransport(handler)) as client:
                return await BackupPoll(store, 'fixture/backups', client, 'UTC', 3600, external)()
        finally:
            module.utc_now = original
    return asyncio.run(go()), store, requests


def task(upid, vmid='731', start=DUE + 4, end=DUE + 240, status='OK'):
    return dict(type='vzdump', id=vmid, node='fixture-node', upid=upid, starttime=start, endtime=end, status=status,
                user='root@pam')


UP1 = 'UPID:fixture-node:0000A1B2:0123ABCD:6761E3A0:vzdump:731:root@pam:'
UP2 = 'UPID:fixture-node:0000A1B3:0123ABCE:6761F3A0:vzdump::root@pam:'


def test_poll_attributes_scheduled_run_and_reports_unplanned(tmp_path):
    unplanned = task(UP2, vmid='', start=DUE + 5000, end=DUE + 6000)
    obs, store, requests = poll(tmp_path, [unplanned, task(UP1)], {UP1: SCHEDULED}, now=DUE + 7200)
    assert all(method == 'GET' for method, _ in requests)
    # Only the run inside the plan window is read; the unplanned run log is not needed.
    assert sum(path.endswith('/log') for _, path in requests) == 1
    rows = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}
    job = rows['fixture-job']
    assert job['state'] == State.OK and job['job_outcome'] == 'OK' and job['restore'] == 'NOT_VERIFIED'
    assert job['automation_state'] == State.OK and job['last_run_at'] == DUE + 240
    assert rows['fixture-off']['automation_state'] == State.EXPECTED_OFFLINE
    extra = rows['vzdump-unplanned']
    assert extra['automation_only'] and extra['automation_state'] == State.UNKNOWN
    assert extra['automation_reason'] == 'automation_schedule_unknown' and extra['last_run_at'] == DUE + 6000
    assert obs.metrics['targets'] == 2 and obs.metrics['unknown'] == 0 and obs.state == State.OK


def test_poll_manual_run_in_window_is_not_attributed(tmp_path):
    obs, store, _ = poll(tmp_path, [task(UP1)], {UP1: MANUAL}, now=DUE + 7200)
    job = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}['fixture-job']
    assert job['automation_state'] == State.CRITICAL and job['automation_reason'] == 'automation_missed'
    assert job['job_outcome'] == 'UNKNOWN'


def test_poll_unreadable_log_or_truncated_history_stays_unknown(tmp_path):
    _, store, _ = poll(tmp_path, [task(UP1)], {}, now=DUE + 7200)
    job = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}['fixture-job']
    assert job['automation_state'] == State.UNKNOWN and job['automation_reason'] == 'automation_history_incomplete'
    # A full page of newer tasks does not prove that the due run never happened.
    newer = [task(f'UPID:fixture-node:0000{i:04X}:0123ABCD:6761E3A0:vzdump:999:root@pam:', vmid='999',
                  start=DUE + 4000 + i, end=DUE + 4001 + i) for i in range(100)]
    (tmp_path / 'b').mkdir()
    _, store, _ = poll(tmp_path / 'b', newer, {}, now=DUE + 7200)
    job = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}['fixture-job']
    assert job['automation_reason'] == 'automation_history_incomplete'


def test_poll_failed_run_and_ambiguous_plans(tmp_path):
    _, store, _ = poll(tmp_path, [task(UP1, status='job errors')], {UP1: SCHEDULED}, now=DUE + 7200)
    job = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}['fixture-job']
    assert job['automation_state'] == State.CRITICAL and job['automation_reason'] == 'automation_failed'
    assert job['state'] == State.CRITICAL and job['reason'] == 'backup_job_failed'
    twin = [dict(id=x, vmid='731', node='fixture-node', storage='fixture-storage', schedule='03:45', enabled=1)
            for x in ('fixture-a', 'fixture-b')]
    (tmp_path / 'c').mkdir()
    _, store, _ = poll(tmp_path / 'c', [task(UP1)], {UP1: SCHEDULED}, now=DUE + 7200, jobs=twin)
    rows = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}
    assert {rows[x]['automation_reason'] for x in ('fixture-a', 'fixture-b')} == {'automation_attribution_ambiguous'}


def test_panel_separates_automation_rows_and_source_loss(tmp_path):
    unplanned = task(UP2, vmid='', start=DUE + 5000, end=DUE + 6000)
    _, store, _ = poll(tmp_path, [unplanned, task(UP1)], {UP1: SCHEDULED}, now=DUE + 7200)
    token = tmp_path / 'token'
    settings = Settings(tmp_path / 'db.sqlite', proxmox=ProxmoxSettings('fixture', 'https://fixture.invalid', 'fixture@pve!bms',
                                                                         token, backup_enabled=True))
    class Scheduler:
        pass
    sched = Scheduler(); sched.settings = settings; sched.store = store
    backups = get_backups(sched, DUE + 7200)
    assert {r['plan_id'] for r in backups} == {'fixture-job', 'fixture-off'}
    automation = get_automation(sched, DUE + 7200)
    assert {r['plan_id']: r['display_state'] for r in automation} == {
        'fixture-job': State.OK, 'fixture-off': State.EXPECTED_OFFLINE, 'vzdump-unplanned': State.UNKNOWN}
    html = page(type('S', (), dict(settings=settings, store=store, healthy=lambda self: True))(), 'automation', 'x', {})
    assert 'vzdump fixture-job / 731' in html and 'vzdump bez harmonogramu (1 w historii)' in html
    assert {r['display_state'] for r in get_automation(sched, DUE + 7200 + 1000)} == {State.STALE}
    store.mark_source_unavailable('fixture/backups', DUE + 7300)
    assert {(r['display_state'], r['display_reason']) for r in get_automation(sched, DUE + 7300)} == {
        (State.UNKNOWN, 'backup_source_unavailable')}


AUDITOR = {'/': {'Datastore.Audit': 1, 'Sys.Audit': 1, 'VM.Audit': 1}}


def test_filtered_catalog_without_privileges_is_judged_from_task_history(tmp_path):
    # Proxmox hides backup volumes from tokens without Datastore.AllocateSpace + VM.Backup, so an empty
    # listing proves nothing: the archive is NOT_VERIFIED and the plan is judged from its vzdump task.
    obs, store, requests = poll(tmp_path, [task(UP1)], {UP1: SCHEDULED}, now=DUE + 7200, catalog=[], permissions=AUDITOR)
    job = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}['fixture-job']
    assert job['state'] == State.OK and job['reason'] == 'backup_job_completed'
    assert job['archive'] == 'NOT_VERIFIED' and job['archive_reason'] == 'backup_catalog_not_permitted'
    assert job['automation_state'] == State.OK
    assert not any('/content' in path for _, path in requests)
    granted = {'/storage/fixture-storage': {'Datastore.AllocateSpace': 1}, '/vms/731': {'VM.Backup': 1}, **AUDITOR}
    (tmp_path / 'g').mkdir()
    _, store, _ = poll(tmp_path / 'g', [task(UP1)], {UP1: SCHEDULED}, now=DUE + 7200, catalog=[], permissions=granted)
    job = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}['fixture-job']
    assert job['reason'] == 'backup_archive_missing'
    (tmp_path / 'n').mkdir()
    # unreadable permissions are a failed observation, not a known gap: still UNKNOWN
    _, store, _ = poll(tmp_path / 'n', [task(UP1)], {UP1: SCHEDULED}, now=DUE + 7200, catalog=[], permissions=None)
    job = {r['plan_id']: r for r in store.backups('fixture/backups', now=DUE + 7200)}['fixture-job']
    assert job['state'] == State.UNKNOWN and job['reason'] == 'backup_catalog_unavailable'
