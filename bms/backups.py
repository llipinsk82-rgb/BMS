"""Separate job outcomes, archive existence, freshness and independent restore evidence."""
from dataclasses import dataclass
from .models import State
from .inventory import validate_timestamp


@dataclass(frozen=True, slots=True)
class BackupAssessment:
    state: State
    reason: str
    job_outcome: str
    archive: str
    integrity: str
    restore: str


def assess_backup(*, now: float, source_available: bool, enabled: bool,
                  last_attempt_outcome: str | None, last_success_at: float | None,
                  latest_archive_at: float | None, due_at: float | None,
                  grace_seconds: float, integrity: str='NOT_VERIFIED',
                  restore: str='NOT_VERIFIED') -> BackupAssessment:
    """Assess one scoped backup plan; caller must match jobs/archives to the actual target."""
    validate_timestamp(now)
    if integrity not in ('NOT_VERIFIED','PASS','FAIL') or restore not in ('NOT_VERIFIED','PASS','FAIL'):
        raise ValueError('invalid independent verification state')
    if last_attempt_outcome not in (None,'OK','FAILED','RUNNING'):
        raise ValueError('invalid job outcome')
    if type(grace_seconds) not in (float,int) or not 0<=grace_seconds<=7*86400:
        raise ValueError('invalid grace period')
    for t in (last_success_at,latest_archive_at,due_at):
        if t is not None: validate_timestamp(t)
    if not source_available:
        return BackupAssessment(State.UNKNOWN,'source_unavailable','UNKNOWN','UNKNOWN','UNKNOWN','UNKNOWN')
    job=last_attempt_outcome or 'UNKNOWN'
    archive='PRESENT' if latest_archive_at is not None else 'MISSING'
    def result(state,reason): return BackupAssessment(state,reason,job,archive,integrity,restore)
    if not enabled: return result(State.EXPECTED_OFFLINE,'backup_disabled')
    if any(t is not None and t>now for t in (last_success_at,latest_archive_at)):
        return result(State.UNKNOWN,'backup_timestamp_invalid')
    if integrity=='FAIL' or restore=='FAIL': return result(State.CRITICAL,'backup_verification_failed')
    if job=='FAILED': return result(State.CRITICAL,'backup_job_failed')
    if due_at is None: return result(State.UNKNOWN,'backup_schedule_unknown')
    overdue=now>=due_at+grace_seconds
    covered=last_success_at is not None and last_success_at>=due_at
    if overdue and not covered:
        return result(State.CRITICAL,'backup_overdue' if job=='RUNNING' else 'backup_missed')
    if job=='RUNNING': return result(State.UNKNOWN,'backup_running')
    if covered and latest_archive_at is None: return result(State.CRITICAL,'backup_archive_missing')
    if covered and latest_archive_at<due_at: return result(State.CRITICAL,'backup_archive_outdated')
    if covered and job=='OK': return result(State.OK,'backup_present')
    return result(State.UNKNOWN,'backup_due_pending')
