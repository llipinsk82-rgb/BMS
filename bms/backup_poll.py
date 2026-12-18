"""Scheduled, read-only backup observations; unknown attribution is not a failed job."""
import asyncio
from dataclasses import asdict
from .adapters.backup_inventory import (latest_archive, matched_job_history, scheduled_run_matches,
                                        target_due, targets_from_jobs, vzdump_command)
from .adapters.proxmox import TASK_LIMIT, SourceUnavailable, has_privilege
from .automation import external_vzdump_state, vzdump_plan_state
from .backups import BackupAssessment
from .inventory import validate_timestamp
from .models import Observation, State, utc_now


def catalog_visible(permissions, target):
    """Proxmox lists a backup volume only to users with these privileges; otherwise it is hidden."""
    return (has_privilege(permissions, f'/storage/{target.storage}', 'Datastore.AllocateSpace')
            and has_privilege(permissions, f'/vms/{target.vmid}', 'VM.Backup'))


def evaluate_target(target, catalog, tasks, *, now, timezone, grace, catalog_reason='backup_catalog_unavailable',
                    catalog_permitted=True):
    """Evaluate independent catalog and explicitly matched task evidence.

    Without the (write-level) listing privileges the archive is NOT_VERIFIED and the plan is judged from
    the vzdump task history alone; the missing listing is a monitoring gap, not an UNKNOWN plan.
    """
    due = target_due(target, now, timezone)
    archive_at = None
    archive = 'UNKNOWN' if catalog_permitted else 'NOT_VERIFIED'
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
                    task_history_available=isinstance(tasks, list), catalog_available=archive not in ('UNKNOWN','NOT_VERIFIED'),
                    archive_reason=None if catalog_permitted else 'backup_catalog_not_permitted')
    if not target.enabled:
        return result(State.EXPECTED_OFFLINE, 'backup_disabled')
    if job == 'FAILED':
        return result(State.CRITICAL, 'backup_job_failed')
    if due is None:
        return result(State.UNKNOWN, 'backup_schedule_unknown')
    if not catalog_permitted:
        covered = success is not None and success >= due
        if job == 'RUNNING':
            return result(State.CRITICAL if now >= due + grace else State.UNKNOWN,
                          'backup_overdue' if now >= due + grace else 'backup_running')
        if covered and job == 'OK':
            return result(State.OK, 'backup_job_completed')
        if now >= due + grace:
            if isinstance(tasks, list):
                return result(State.CRITICAL, 'backup_missed')
            return result(State.UNKNOWN, 'backup_evidence_incomplete')
        return result(State.UNKNOWN, 'backup_due_pending')
    if archive == 'UNKNOWN':
        return result(State.UNKNOWN, catalog_reason)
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


MAX_LOG_READS = 32


def plan_history_run(target, row):
    """A task started by the Proxmox scheduler for this plan at its scheduled minute (UTC schedules only).

    Used only to keep earlier plan runs out of the 'unplanned' list; plan states still need log proof.
    """
    import re
    from datetime import datetime, timezone
    start = _start(row)
    match = re.fullmatch(r'(?:(mon|tue|wed|thu|fri|sat|sun) )?([01]\d|2[0-3]):([0-5]\d)', target.schedule or '')
    if start is None or not match or row.get('node') != target.node or str(row.get('id')) != str(target.vmid):
        return False
    when = datetime.fromtimestamp(start, timezone.utc)
    weekday, hour, minute = match.groups()
    if weekday and when.strftime('%a').lower() != weekday:
        return False
    scheduled = when.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0).timestamp()
    return 0 <= start - scheduled < 120


def _start(row):
    value = row.get('starttime')
    return value if type(value) in (int, float) else None


def history_covers(tasks, due):
    """A full page of tasks that are all newer than the due time cannot prove a missed run."""
    starts = [s for row in tasks if isinstance(row, dict) and (s := _start(row)) is not None]
    return len(tasks) < TASK_LIMIT or (bool(starts) and min(starts) <= due)


class BackupPoll:
    def __init__(self, store, source_id, client, timezone, grace, external=()):
        self.store, self.source_id, self.client = store, source_id, client
        self.timezone, self.grace = timezone, grace
        self.external = tuple(external)

    async def _read(self, call, *args):
        try:
            rows = await call(*args)
            return rows if isinstance(rows, list) else None
        except (SourceUnavailable, ValueError):
            return None

    async def _attribute(self, target, plan_guests, tasks, now, reads, attributed, unresolved, ambiguous):
        """Runs of this plan in its current due window, proven by each task's own log header."""
        if not isinstance(tasks, list):
            return [], False
        due = target_due(target, now, self.timezone)
        if due is None or not target.enabled or ambiguous or len(plan_guests) != 1:
            return [], False
        complete = history_covers(tasks, due)
        runs = []
        for row in tasks:
            if not (isinstance(row, dict) and row.get('type') == 'vzdump' and row.get('node') == target.node
                    and str(row.get('id')) == str(target.vmid) and isinstance(row.get('upid'), str)
                    and (start := _start(row)) is not None and due <= start < min(due + self.grace, now + 1)):
                continue
            if reads[0] >= MAX_LOG_READS:
                unresolved.add(row['upid']); complete = False; continue
            reads[0] += 1
            try:
                command = vzdump_command(await self.client.task_log_head(target.node, row['upid']))
            except (SourceUnavailable, ValueError):
                unresolved.add(row['upid']); complete = False; continue
            if scheduled_run_matches(target, plan_guests, command):
                attributed.add(row['upid'])
                runs.append(dict(row, job_id=target.plan_id, storage=target.storage))
        return runs, complete

    async def _external(self, job, nodes, tasks, now, reads, attributed):
        """One declared external daily job, attributed by window AND by its vzdump command."""
        base = dict(plan_id=job.job_id, vmid=0, automation_only=True, external=True,
                    schedule=f'codziennie {job.window_start}–{job.window_end} UTC')
        node = job.node or (nodes[0] if len(nodes) == 1 else None)
        if node is not None and node not in tasks:
            tasks[node] = await self._read(self.client.backup_tasks, node)
            nodes.append(node)
        node_tasks = tasks.get(node) if node is not None else None
        if node_tasks is None:
            return dict(base, node=node, state=State.UNKNOWN, reason='automation_history_incomplete',
                        automation_state=State.UNKNOWN, automation_reason='automation_history_incomplete')
        oldest = job.windows(now)[1][0]
        matched, unresolved = [], False
        for row in node_tasks:
            if not (isinstance(row, dict) and row.get('type') == 'vzdump' and row.get('upid') not in attributed
                    and isinstance(row.get('upid'), str) and (start := _start(row)) is not None
                    and oldest <= start <= now and job.in_any_window(start)):
                continue
            if reads[0] >= MAX_LOG_READS:
                unresolved = True; continue
            reads[0] += 1
            try:
                command = vzdump_command(await self.client.task_log_head(node, row['upid']))
            except (SourceUnavailable, ValueError):
                unresolved = True; continue
            if job.matches_command(command):
                matched.append(row)
                attributed.add(row['upid'])
        observation, start, runs = external_vzdump_state(
            job, matched, now=now, history_covers=lambda due: not unresolved and history_covers(node_tasks, due))
        latest = max(runs, key=_start, default=None)
        end = latest.get('endtime') if latest else None
        return dict(base, node=node, due_at=start, state=observation.state, reason=observation.reason,
                    automation_state=observation.state, automation_reason=observation.reason,
                    last_run_at=end if type(end) in (int, float) and end <= now else None,
                    last_run_status=latest.get('status') if latest and isinstance(latest.get('status'), str) else None,
                    runs_seen=len(runs))

    async def __call__(self):
        try:
            raw = await self.client.backup_jobs()
            targets, unsupported = targets_from_jobs(raw)
            groups = sorted({(t.node, t.storage) for t in targets})
            nodes = sorted({t.node for t in targets})
            if len(groups) + len(nodes) > 32:
                raise ValueError('too many backup endpoints')
            try:
                permissions = await self.client.permissions()
            except (SourceUnavailable, ValueError):
                permissions = None
            visible = {t: catalog_visible(permissions, t) for t in targets}
            catalogs = {}
            for node, storage in groups:
                if any(visible[t] for t in targets if (t.node, t.storage) == (node, storage)):
                    catalogs[node, storage] = await self._read(self.client.backup_catalog, node, storage)
            tasks = {}
            for node in nodes:
                tasks[node] = await self._read(self.client.backup_tasks, node)
            now = utc_now()
            guests = {}
            for t in targets:
                guests.setdefault(t.plan_id, set()).add(t.vmid)
            signature = {}
            for t in targets:
                key = (t.node, t.storage, frozenset(guests[t.plan_id]), t.schedule)
                signature.setdefault(key, set()).add(t.plan_id)
            reads, attributed_upids, unresolved_upids = [0], set(), set()
            rows = []
            for target in targets:
                plan_guests = frozenset(guests[target.plan_id])
                ambiguous = len(signature[target.node, target.storage, plan_guests, target.schedule]) > 1
                runs, complete = await self._attribute(target, plan_guests, tasks[target.node], now, reads,
                                                       attributed_upids, unresolved_upids, ambiguous)
                evidence = runs if complete or runs else None
                # An empty listing without the listing privileges proves nothing: never MISSING.
                row = evaluate_target(target, catalogs.get((target.node, target.storage)) if visible[target] else None,
                                      evidence, now=now, timezone=self.timezone, grace=self.grace,
                                      catalog_reason='backup_catalog_unavailable' if visible[target] or permissions is None else 'backup_catalog_not_permitted',
                                      catalog_permitted=permissions is None or visible[target])
                due = row['due_at']
                if ambiguous and target.enabled:
                    automation = Observation(State.UNKNOWN, 'automation_attribution_ambiguous', observed_at=now)
                else:
                    automation = vzdump_plan_state(enabled=target.enabled, due_at=due, runs=runs,
                                                   history_complete=complete, now=now, grace=self.grace)
                latest = max(runs, key=_start, default=None)
                rows.append(dict(asdict(target), **row, automation_state=automation.state,
                                 automation_reason=automation.reason,
                                 last_run_at=latest.get('endtime') if latest else None,
                                 last_run_status=latest.get('status') if latest else None))
            for plan in unsupported:
                rows.append(dict(plan_id=plan, vmid=0, state=State.UNKNOWN,
                                 reason='backup_selector_unknown'))
            for job in self.external:
                rows.append(await self._external(job, nodes, tasks, now, reads, attributed_upids))
            # Earlier runs of Proxmox plans (outside the current due window) are history, not unplanned work.
            history_upids = {r.get('upid') for node in nodes for r in tasks[node] or ()
                             if isinstance(r, dict) and r.get('type') == 'vzdump'
                             and (any(plan_history_run(t, r) for t in targets)
                                  or any(j.in_any_window(_start(r)) and (j.node or r.get('node')) == r.get('node')
                                         and _start(r) < j.windows(now)[1][0] for j in self.external
                                         if _start(r) is not None and r.get('upid') not in attributed_upids))}
            attributed_upids |= history_upids
            for node in nodes:
                extra = [r for r in tasks[node] or () if isinstance(r, dict) and r.get('type') == 'vzdump'
                         and r.get('upid') not in attributed_upids | unresolved_upids and _start(r) is not None
                         and _start(r) <= now]
                if extra:
                    latest = max(extra, key=_start)
                    end = latest.get('endtime')
                    # Runs outside every configured plan: no readable schedule, so never on time or missed.
                    rows.append(dict(plan_id='vzdump-unplanned', vmid=0, node=node, automation_only=True, informational=True,
                                     state=State.UNKNOWN, reason='automation_schedule_unknown',
                                     automation_state=State.UNKNOWN, automation_reason='automation_schedule_unknown',
                                     last_run_at=end if type(end) in (int, float) and end <= now else None,
                                     last_run_status=latest.get('status') if isinstance(latest.get('status'), str) else None,
                                     last_run_guests=str(latest.get('id', ''))[:64], runs_seen=len(extra)))
            self.store.apply_backup_snapshot(self.source_id, rows, now)
            rows = [row for row in rows if not row.get('automation_only')]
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
