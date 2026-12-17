"""Normalize scoped backup plans and catalogs; ambiguous task attribution remains unknown."""
from dataclasses import dataclass
import re
import shlex
from ..backup_schedule import previous_due
from ..inventory import validate_timestamp
from ..models import validate_id


@dataclass(frozen=True, slots=True)
class BackupTarget:
    plan_id: str
    vmid: int
    node: str
    storage: str
    schedule: str
    enabled: bool


def targets_from_jobs(records: list) -> tuple[list[BackupTarget], list[str]]:
    if not isinstance(records, list) or len(records)>10000:
        raise ValueError("invalid backup job list")
    targets, unsupported = [], []
    seen=set()
    for row in records:
        if not isinstance(row,dict):
            raise ValueError("invalid backup job record")
        plan_id=row.get('id');validate_id(plan_id)
        if plan_id in seen:
            raise ValueError("duplicate backup plan")
        seen.add(plan_id)
        # Dynamic selectors need their own inventory policy; never silently expand them.
        vmids=row.get('vmid');node=row.get('node');storage=row.get('storage');schedule=row.get('schedule')
        if (row.get('all') or row.get('pool') or row.get('exclude') or not isinstance(vmids,str)
            or not isinstance(node,str) or not isinstance(storage,str) or not isinstance(schedule,str)
            or type(row.get('enabled')) not in (bool,int) or row['enabled'] not in (0,1)):
            unsupported.append(plan_id);continue
        validate_id(node);validate_id(storage)
        pieces=vmids.split(',')
        if any(not x.isascii() or not x.isdigit() or not 100<=int(x)<=999999999 for x in pieces):
            unsupported.append(plan_id);continue
        if len(set(map(int,pieces)))!=len(pieces):
            raise ValueError("duplicate backup target")
        targets.extend(BackupTarget(plan_id,int(v),node,storage,schedule,bool(row['enabled'])) for v in pieces)
    return targets,unsupported


def latest_archive(target: BackupTarget, records: list, *, now: float) -> float | None:
    validate_timestamp(now)
    if not isinstance(records,list) or len(records)>100000:
        raise ValueError("invalid archive list")
    timestamps=[]
    for row in records:
        if not isinstance(row,dict):raise ValueError("invalid archive record")
        if row.get('vmid')!=target.vmid:continue
        volid=row.get('volid')
        if not isinstance(volid,str) or not volid.startswith(target.storage+':backup/'):
            continue
        timestamp=row.get('ctime');validate_timestamp(timestamp)
        if timestamp>now:raise ValueError("future archive timestamp")
        timestamps.append(timestamp)
    return max(timestamps,default=None)


def target_due(target: BackupTarget, now: float, source_timezone: str) -> float | None:
    return previous_due(target.schedule,now,source_timezone)


def matched_job_history(target: BackupTarget, tasks: list) -> list[dict]:
    """Only explicit plan and storage attribution is accepted, not a VMID match alone.

    Proxmox task summaries lack these fields; BackupPoll adds them only after the task's
    own log header matched the plan (see scheduled_run_matches).
    """
    return [row for row in tasks if isinstance(row,dict) and row.get('type')=='vzdump'
        and str(row.get('id'))==str(target.vmid) and row.get('job_id')==target.plan_id
        and row.get('storage')==target.storage and row.get('node')==target.node]


_JOB_HEAD = re.compile(r"INFO: starting new backup job: vzdump (.{1,4000})")


def vzdump_command(line) -> tuple[frozenset[int], dict[str, str]] | None:
    """Parse a vzdump task's first log line into its guest set and options; None if unclear."""
    if not isinstance(line, str) or not (match := _JOB_HEAD.fullmatch(line.strip())):
        return None
    try:
        words = shlex.split(match.group(1))
    except ValueError:
        return None
    guests = []
    while words and words[0].isascii() and words[0].isdigit():
        guests.append(int(words.pop(0)))
    options = {}
    while words:
        key = words.pop(0)
        if not key.startswith('--') or len(key) < 3 or not words or words[0].startswith('--') or key[2:] in options:
            return None
        options[key[2:]] = words.pop(0)
    if not guests or len(set(guests)) != len(guests):
        return None
    return frozenset(guests), options


def scheduled_run_matches(target: BackupTarget, plan_guests: frozenset, command) -> bool:
    """A run belongs to a plan only if the logged guest set, storage and node equal the plan's.

    The Proxmox scheduler passes --node for configured jobs; ad-hoc CLI runs normally do not.
    """
    if command is None:
        return False
    guests, options = command
    return guests == plan_guests and options.get('storage') == target.storage and options.get('node') == target.node
