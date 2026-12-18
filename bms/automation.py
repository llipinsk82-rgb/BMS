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


_HHMM = __import__("re").compile(r"([01]\d|2[0-3]):([0-5]\d)")


@dataclass(frozen=True, slots=True)
class ExternalVzdump:
    """A daily vzdump run started outside Proxmox backup plans (e.g. a host cron job).

    Window times are UTC, start < end (no midnight crossing). Every vzdump task on the node that no
    Proxmox plan claims and that starts inside the window counts as a run of this job.
    """
    job_id: str
    window_start: str
    window_end: str
    node: str | None = None
    # Optional storage the job writes to; when set, a run must name it in its vzdump command.
    storage: str | None = None

    def __post_init__(self):
        from .models import validate_id
        validate_id(self.job_id)
        if self.storage is not None:
            validate_id(self.storage)
        if self.job_id == "vzdump-unplanned":
            raise ValueError("reserved job identifier")
        if self.node is not None:
            validate_id(self.node)
        for value in (self.window_start, self.window_end):
            if not isinstance(value, str) or not _HHMM.fullmatch(value):
                raise ValueError("window must be HH:MM (UTC)")
        if self.minutes(self.window_start) >= self.minutes(self.window_end):
            raise ValueError("window must start before it ends on the same UTC day")

    @staticmethod
    def minutes(value: str) -> int:
        hour, minute = value.split(":")
        return int(hour) * 60 + int(minute)

    def windows(self, now: float) -> tuple[tuple[float, float], tuple[float, float]]:
        """(today's window, the previous window) as UTC timestamps."""
        day = now - now % 86400
        start, end = self.minutes(self.window_start) * 60, self.minutes(self.window_end) * 60
        return (day + start, day + end), (day - 86400 + start, day - 86400 + end)

    def matches_command(self, command) -> bool:
        """A run of this job: a parsed vzdump command not started by the Proxmox scheduler (no --node)."""
        if command is None:
            return False
        _, options = command
        return "node" not in options and (self.storage is None or options.get("storage") == self.storage)

    def in_any_window(self, timestamp: float) -> bool:
        offset = (timestamp % 86400) / 60
        return self.minutes(self.window_start) <= offset < self.minutes(self.window_end)


def external_vzdump_state(job: ExternalVzdump, tasks: list[dict], *, now: float,
                          history_covers) -> tuple[Observation, float, list[dict]]:
    """State of a declared external daily vzdump from the runs in its window.

    The open window is judged only once it has runs; otherwise the last closed window is judged.
    Returns (observation, window start, runs in that window).
    """
    def result(state, reason, start, runs):
        return Observation(state, reason, observed_at=now), start, runs
    def runs_in(start, end):
        return [t for t in tasks if type(t.get("starttime")) in (int, float) and start <= t["starttime"] < end
                and t["starttime"] <= now]
    (today_start, today_end), previous = job.windows(now)
    if today_start <= now < today_end and runs_in(today_start, today_end):
        start, end, closed = today_start, today_end, False
    elif now >= today_end:
        start, end, closed = today_start, today_end, True
    else:
        (start, end), closed = previous, True
    runs = runs_in(start, end)
    if not runs:
        if history_covers(start):
            return result(State.CRITICAL, "automation_missed", start, runs)
        return result(State.UNKNOWN, "automation_history_incomplete", start, runs)
    statuses = []
    for run in runs:
        status = run.get("status")
        running = run.get("endtime") is None or (isinstance(status, str) and status.upper() == "RUNNING")
        if running:
            statuses.append("RUNNING")
        elif status == "OK":
            statuses.append("OK")
        elif not isinstance(status, str) or not status or status.upper().startswith("WARNING") or status.upper() == "UNKNOWN":
            statuses.append("UNKNOWN")
        else:
            statuses.append("FAILED")
    if "FAILED" in statuses:
        return result(State.CRITICAL, "automation_failed", start, runs)
    if "RUNNING" in statuses:
        return result(State.CRITICAL if closed else State.UNKNOWN,
                      "automation_overdue" if closed else "automation_running", start, runs)
    if "UNKNOWN" in statuses:
        return result(State.UNKNOWN, "automation_outcome_unknown", start, runs)
    return result(State.OK, "automation_completed", start, runs)
