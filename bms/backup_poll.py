"""Scheduled, read-only backup observations; unknown attribution is not a failed job."""
import asyncio
from dataclasses import asdict
from .adapters.backup_inventory import latest_archive, matched_job_history, target_due, targets_from_jobs
from .adapters.proxmox import SourceUnavailable
from .backups import BackupAssessment
from .inventory import validate_timestamp
from .models import Observation, State, utc_now


def evaluate_target(target, catalog, tasks, *, now, timezone, grace):
    """Evaluate independent catalog and explicitly matched task evidence."""
    due = target_due(target, now, timezone)
    archive_at = None
    archive = 'UNKNOWN'
    if catalog is not None:
        try:
            archive_at = latest_archive(target, catalog, now=now)
            archive = 'PRESENT' if archive_at is not None else 'MISSING'
        except ValueError:
            pass
    history = []
    if isinstance(tasks, list):
        for row in matched_job_history(target, tasks):
            end = row.get('endtime')
            status = row.get('status')
            running = isinstance(status, str) and status.upper() == 'RUNNING' and end is None
            timestamp = row.get('starttime') if running else end
            try:
                validate_timestamp(timestamp)
            except ValueError:
                continue
            if timestamp > now or not isinstance(status, str) or not status.strip():
                continue
            if running:
                outcome = 'RUNNING'
            elif status == 'OK':
                outcome = 'OK'
            elif status.upper() in ('UNKNOWN', 'RUNNING', 'WARNING', 'WARNINGS'):
                outcome = 'UNKNOWN'
            else:
                outcome = 'FAILED'
            history.append((timestamp, outcome))
    history.sort(reverse=True)
    # Conflicting records at the latest timestamp are not a reliable outcome.
    outcomes = {status for end, status in history if end == history[0][0]} if history else set()
    job = next(iter(outcomes)) if len(outcomes) == 1 else 'UNKNOWN'
    success = max((end for end, status in history if status == 'OK'), default=None)
    def result(state, reason):
        return dict(asdict(BackupAssessment(state, reason, job, archive, 'NOT_VERIFIED', 'NOT_VERIFIED')),
                    due_at=due, latest_archive_at=archive_at, last_success_at=success,
                    task_history_available=isinstance(tasks, list), catalog_available=archive!='UNKNOWN')
    if not target.enabled:
        return result(State.EXPECTED_OFFLINE, 'backup_disabled')
    if job == 'FAILED':
        return result(State.CRITICAL, 'backup_job_failed')
    if due is None:
        return result(State.UNKNOWN, 'backup_schedule_unknown')
    if archive == 'UNKNOWN':
        return result(State.UNKNOWN, 'backup_catalog_unavailable')
    overdue = now >= due + grace
    if overdue and (archive_at is None or archive_at < due):
        if job == 'RUNNING':
            return result(State.CRITICAL, 'backup_overdue')
        return result(State.CRITICAL, 'backup_archive_missing' if archive_at is None else 'backup_archive_outdated')
    if job == 'RUNNING':
        return result(State.UNKNOWN, 'backup_running')
    if archive_at is None or archive_at < due:
        return result(State.UNKNOWN, 'backup_due_pending')
    if job == 'OK' and success is not None and success >= due:
        return result(State.OK, 'backup_present')
    return result(State.UNKNOWN, 'backup_task_attribution_unknown')


class BackupPoll:
    def __init__(self, store, source_id, client, timezone, grace):
        self.store, self.source_id, self.client = store, source_id, client
        self.timezone, self.grace = timezone, grace

    async def _read(self, call, *args):
        try:
            rows = await call(*args)
            return rows if isinstance(rows, list) else None
        except (SourceUnavailable, ValueError):
            return None

    async def __call__(self):
        try:
            raw = await self.client.backup_jobs()
            targets, unsupported = targets_from_jobs(raw)
            groups = sorted({(t.node, t.storage) for t in targets})
            nodes = sorted({t.node for t in targets})
            if len(groups) + len(nodes) > 32:
                raise ValueError('too many backup endpoints')
            catalogs = {}
            for node, storage in groups:
                catalogs[node, storage] = await self._read(self.client.backup_catalog, node, storage)
            tasks = {}
            for node in nodes:
                tasks[node] = await self._read(self.client.backup_tasks, node)
            now = utc_now()
            rows = []
            for target in targets:
                row = evaluate_target(target, catalogs[target.node, target.storage], tasks[target.node],
                                      now=now, timezone=self.timezone, grace=self.grace)
                rows.append(dict(asdict(target), **row))
            for plan in unsupported:
                rows.append(dict(plan_id=plan, vmid=0, state=State.UNKNOWN,
                                 reason='backup_selector_unknown'))
            self.store.apply_backup_snapshot(self.source_id, rows, now)
            unavailable = sum(row['state'] == State.UNKNOWN for row in rows)
            return Observation(State.UNKNOWN if unavailable else State.OK,
                               'backup_evidence_incomplete' if unavailable else 'backup_snapshot_received',
                               {'targets': len(rows), 'unknown': unavailable,
                                'critical': sum(row['state'] == State.CRITICAL for row in rows)}, now)
        except asyncio.CancelledError:
            self.store.mark_source_unavailable(self.source_id, utc_now())
            raise
        except (SourceUnavailable, ValueError):
            now = utc_now()
            self.store.mark_source_unavailable(self.source_id, now)
            return Observation(State.UNKNOWN, 'backup_source_unavailable', observed_at=now)
