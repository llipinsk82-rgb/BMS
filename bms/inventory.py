"""Stable source identities and observed versus expected state."""
from dataclasses import dataclass
import math
from .models import State, validate_id


def validate_timestamp(value: float) -> None:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("invalid source timestamp")


@dataclass(frozen=True, slots=True)
class InventoryObject:
    object_id: str
    kind: str
    name: str

    def __post_init__(self):
        validate_id(self.object_id)
        validate_id(self.kind)
        if not isinstance(self.name, str) or not 1 <= len(self.name) <= 256 or any(ord(c)<32 for c in self.name):
            raise ValueError("invalid object name")


def machine_state(actual: str, expected: str, source_available: bool = True) -> tuple[State, str]:
    if expected not in ("pending", "running", "stopped", "any"):
        raise ValueError("invalid expected state")
    if not source_available or actual not in ("running", "stopped"):
        return State.UNKNOWN, "source_unavailable" if not source_available else "machine_state_unknown"
    if expected == "pending":
        return State.UNKNOWN, "policy_pending"
    if actual == "stopped" and expected in ("stopped", "any"):
        return State.EXPECTED_OFFLINE, "expected_offline"
    if actual != expected and expected != "any":
        return State.CRITICAL, "unexpected_machine_state"
    return State.OK, "expected_state"
