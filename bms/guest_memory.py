"""Guest memory from Sentinel telemetry, kept separate from the Proxmox memory figure.

Sentinel agents report (Hub host row, `telemetry` object): memory_total_bytes (MemTotal) and
memory_available_bytes (MemAvailable), stamped by `telemetry_updated_at`. Swap is read from
swap_total_bytes / swap_free_bytes (SwapTotal / SwapFree) when the agent reports them; agent 0.1.0
does not, so swap is "no data" until it does. Nothing here contacts any host.

Memory pressure = 100 * (1 - MemAvailable / MemTotal): page cache that the kernel can reclaim is
counted as available, so a large cache is not pressure. Only a FRESH guest measurement may drive
the RAM threshold to CRITICAL. Without one the Proxmox value is shown as a labelled fallback; for a
VM it includes the guest page cache and is capped at WARNING (not confirmed guest pressure).
"""
from dataclasses import dataclass
from datetime import datetime
import math

from .inventory import ram_includes_cache, usage

MAX_BYTES = 1 << 60  # sanity bound (1 EiB); larger values are treated as invalid data


def _bytes(value):
    return value if type(value) is int and 0 <= value <= MAX_BYTES else None


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    return stamp.timestamp() if stamp.tzinfo is not None else None


def telemetry_memory(row):
    """Normalized memory block of one Hub host row; None when the row carries no memory telemetry.
    Invalid numbers become None (no data), never 0."""
    telemetry = row.get("telemetry") if isinstance(row, dict) else None
    if not isinstance(telemetry, dict):
        return None
    total, available = _bytes(telemetry.get("memory_total_bytes")), _bytes(telemetry.get("memory_available_bytes"))
    if total is None or total == 0 or available is None or available > total:
        total = available = None
    swap_total, swap_free = _bytes(telemetry.get("swap_total_bytes")), _bytes(telemetry.get("swap_free_bytes"))
    if swap_total is None or swap_free is None or swap_free > swap_total:
        swap_total = swap_free = None
    os_name = telemetry.get("os_name")
    os_name = os_name[:64] if isinstance(os_name, str) and all(32 <= ord(c) < 127 for c in os_name) else None
    measured = _timestamp(row.get("telemetry_updated_at"))
    if total is None and swap_total is None:
        return None
    return dict(total=total, available=available, swap_total=swap_total, swap_free=swap_free,
                os_name=os_name, measured_at=measured)


@dataclass(frozen=True, slots=True)
class GuestReading:
    total: int
    available: int
    swap_total: int | None
    swap_free: int | None
    measured_at: float

    @property
    def pressure(self) -> float:
        return max(0.0, min(100.0, 100 * (1 - self.available / self.total)))

    @property
    def swap(self) -> float | None:
        """Swap used in percent; None when not reported or when the guest has no swap."""
        if self.swap_total is None or self.swap_free is None or self.swap_total == 0:
            return None
        return max(0.0, min(100.0, 100 * (1 - self.swap_free / self.swap_total)))


def guest_reading(agent, now, max_age):
    """(GuestReading | None, reason). agent is a stored agent row (normalize_agents + snapshot fields)."""
    if agent is None:
        return None, "guest_memory_missing"
    if not agent.get("source_available"):
        return None, "guest_memory_source_unavailable"
    memory = agent.get("memory")
    if not isinstance(memory, dict) or memory.get("total") is None:
        return None, "guest_memory_missing"
    os_name = memory.get("os_name")
    if not os_name or "linux" not in os_name.lower():
        return None, "guest_memory_not_linux"
    measured = memory.get("measured_at")
    observed = agent.get("observed_at")
    if type(measured) not in (int, float) or not math.isfinite(measured) or not 0 <= now - measured < max_age:
        return None, "guest_memory_stale"
    if type(observed) not in (int, float) or not 0 <= now - observed < max_age:
        return None, "guest_memory_stale"
    return GuestReading(memory["total"], memory["available"], memory.get("swap_total"),
                        memory.get("swap_free"), measured), "guest_memory_fresh"


@dataclass(frozen=True, slots=True)
class MemoryView:
    """What the panel shows and judges for one machine's RAM."""
    ram: float | None            # percent used for thresholds (guest pressure, or Proxmox fallback)
    source: str                  # "guest" | "proxmox_fallback" | "proxmox"
    capped: bool                 # True: may never exceed WARNING (unconfirmed guest pressure)
    proxmox_ram: float | None    # Proxmox figure, always shown separately
    guest: GuestReading | None
    guest_reason: str | None     # None when no guest mapping is configured

    @property
    def label(self) -> str:
        if self.source == "guest":
            return "RAM gościa"
        if self.capped:
            return "RAM Proxmox (zastępczo)" if self.source == "proxmox_fallback" else "RAM z cache"
        return "RAM Proxmox (zastępczo)" if self.source == "proxmox_fallback" else "RAM"


def memory_view(kind, metrics, agent=None, now=None, max_age=180.0, mapped=False):
    """Combine the Proxmox value with the mapped guest's Sentinel measurement (if any)."""
    proxmox = usage(metrics)[1]
    cached = ram_includes_cache(kind)
    if not mapped:
        return MemoryView(proxmox, "proxmox", cached, proxmox, None, None)
    reading, reason = guest_reading(agent, now, max_age)
    if reading is not None:
        return MemoryView(reading.pressure, "guest", False, proxmox, reading, reason)
    return MemoryView(proxmox, "proxmox_fallback", cached, proxmox, None, reason)
