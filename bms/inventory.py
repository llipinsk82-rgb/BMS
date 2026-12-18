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


# Resource usage thresholds (CPU, RAM, disk, storage), in percent.
USAGE_WARNING = 80.0
USAGE_CRITICAL = 90.0


def _ratio(used, total):
    if type(used) in (int, float) and type(total) in (int, float) and math.isfinite(used) and math.isfinite(total) and total > 0:
        return max(0.0, min(100.0, 100 * used / total))
    return None


def usage(metrics: dict) -> tuple[float | None, float | None, float | None]:
    """(cpu, ram, disk) in percent from raw source metrics; None means no data, never 0%."""
    metrics = metrics if isinstance(metrics, dict) else {}
    cpu = metrics.get("cpu_percent")
    cpu = max(0.0, min(100.0, float(cpu))) if type(cpu) in (int, float) and math.isfinite(cpu) else None
    return (cpu, _ratio(metrics.get("memory_used_bytes"), metrics.get("memory_capacity_bytes")),
            _ratio(metrics.get("filesystem_used_bytes"), metrics.get("filesystem_capacity_bytes")))


def usage_state(value: float | None) -> State | None:
    """WARNING from 80 %, CRITICAL from 90 %; None when there is no value (no judgement, not OK)."""
    if value is None:
        return None
    return State.CRITICAL if value >= USAGE_CRITICAL else State.WARNING if value >= USAGE_WARNING else State.OK


def ram_includes_cache(kind: str) -> bool:
    """Proxmox VM memory (mem = balloon total_mem - free_mem, i.e. MemFree-based) counts the guest page
    cache as used. No read-only (PVEAuditor / VM.GuestAgent.Audit) endpoint exposes the guest's
    MemAvailable, so every QEMU RAM figure is cache-inclusive. LXC and node values are not."""
    return kind == "qemu"


def usage_level(cpu, ram, disk, ram_cached: bool = False) -> State | None:
    """Worst threshold state. A RAM value that includes the guest cache is capped at WARNING:
    it can never make a machine CRITICAL on its own."""
    states = [usage_state(v) for v in (cpu, disk) if v is not None]
    if ram is not None:
        level = usage_state(ram)
        states.append(State.WARNING if ram_cached and level == State.CRITICAL else level)
    for candidate in (State.CRITICAL, State.WARNING, State.OK):
        if candidate in states:
            return candidate
    return None
