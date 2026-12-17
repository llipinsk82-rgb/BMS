from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import math
import re


class State(StrEnum):
    OK = "OK"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"
    UNKNOWN = "UNKNOWN"
    STALE = "STALE"
    MAINTENANCE = "MAINTENANCE"
    EXPECTED_OFFLINE = "EXPECTED_OFFLINE"


def utc_now() -> float:
    return datetime.now(timezone.utc).timestamp()


def validate_id(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,128}", value):
        raise ValueError("invalid stable identifier")


@dataclass(frozen=True, slots=True)
class Observation:
    state: State
    reason: str
    metrics: dict[str, float | int | None] = field(default_factory=dict)
    observed_at: float = field(default_factory=utc_now)

    def __post_init__(self):
        if not isinstance(self.state, State):
            raise ValueError("invalid state")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.reason):
            raise ValueError("reason must be a stable code, not raw logs")
        if not isinstance(self.observed_at, (int, float)) or not math.isfinite(self.observed_at) or self.observed_at <= 0:
            raise ValueError("invalid observation timestamp")
        if len(self.metrics) > 32:
            raise ValueError("too many metrics")
        for key, value in self.metrics.items():
            validate_id(key)
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError("metric must be finite numeric or null")


@dataclass(frozen=True, slots=True)
class CheckSpec:
    check_id: str
    object_id: str
    interval: float
    timeout: float
    stale_after: float

    def __post_init__(self):
        validate_id(self.check_id)
        validate_id(self.object_id)
        for value in (self.interval, self.timeout, self.stale_after):
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("invalid timing")
        if self.timeout > self.interval or self.stale_after < self.interval + self.timeout:
            raise ValueError("inconsistent timeout or stale threshold")
