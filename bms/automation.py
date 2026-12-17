"""Evaluate explicit job evidence without equating a heartbeat to a completed job."""
from dataclasses import dataclass
import math
from .models import Observation, State, utc_now


@dataclass(frozen=True, slots=True)
class JobEvidence:
    enabled: bool
    observed_at: float
    last_completed_at: float | None
    last_exit_code: int | None
    heartbeat_at: float | None = None


def evaluate_job(evidence: JobEvidence, *, due_at: float, grace: float,
                 stale_after: float, now: float | None = None) -> Observation:
    now = utc_now() if now is None else now
    def result(state, reason):
        return Observation(state, reason, observed_at=now)
    values = [due_at, grace, stale_after, evidence.observed_at]
    if (any(type(v) not in (int,float) or not math.isfinite(v) for v in values)
            or grace < 0 or stale_after <= 0 or evidence.observed_at > now
            or evidence.observed_at <= 0 or type(evidence.enabled) is not bool):
        return result(State.UNKNOWN, "automation_evidence_invalid")
    if now-evidence.observed_at >= stale_after:
        return result(State.STALE, "automation_source_stale")
    if not evidence.enabled:
        return result(State.EXPECTED_OFFLINE, "automation_disabled")
    completed, code = evidence.last_completed_at, evidence.last_exit_code
    if completed is not None and (type(completed) not in (int,float)
            or not math.isfinite(completed) or not 0 < completed <= evidence.observed_at):
        return result(State.UNKNOWN, "automation_evidence_invalid")
    if (completed is None) != (code is None) or (code is not None and type(code) is not int):
        return result(State.UNKNOWN, "automation_evidence_invalid")
    if completed is not None and code != 0:
        return result(State.CRITICAL, "automation_failed")
    if now >= due_at+grace and (completed is None or completed < due_at):
        return result(State.CRITICAL, "automation_missed")
    if completed is None or completed < due_at:
        return result(State.UNKNOWN, "automation_completion_pending")
    return result(State.OK, "automation_completed")


def vzdump_plan_state(*, enabled: bool, due_at: float | None, runs: list[dict], history_complete: bool,
                      now: float, grace: float) -> Observation:
    """State of one scheduled vzdump plan from runs attributed to its current due window."""
    def result(state, reason):
        return Observation(state, reason, observed_at=now)
    if not enabled:
        return result(State.EXPECTED_OFFLINE, "automation_disabled")
    if due_at is None:
        return result(State.UNKNOWN, "automation_schedule_unknown")
    latest = max(runs, key=lambda r: r["starttime"], default=None)
    if latest is not None:
        status = latest.get("status")
        if latest.get("endtime") is None or (isinstance(status, str) and status.upper() == "RUNNING"):
            if now < due_at + grace:
                return result(State.UNKNOWN, "automation_running")
            return result(State.CRITICAL, "automation_overdue")
        if not isinstance(status, str) or not status or status.upper().startswith("WARNING"):
            return result(State.UNKNOWN, "automation_outcome_unknown")
    elif not history_complete:
        return result(State.UNKNOWN, "automation_history_incomplete")
    evidence = JobEvidence(True, now, latest["endtime"] if latest else None,
                           (0 if latest["status"] == "OK" else 1) if latest else None)
    return evaluate_job(evidence, due_at=due_at, grace=grace, stale_after=1.0, now=now)
