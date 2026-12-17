"""Proxmox discovery probe, independent of Sentinel and the operator UI."""
import asyncio
from .adapters.proxmox import ProxmoxClient, machines_from_resources
from .models import Observation, State, utc_now
from .storage import Store


class ProxmoxDiscovery:
    def __init__(self, store: Store, source_id: str, client: ProxmoxClient):
        self.store, self.source_id, self.client = store, source_id, client

    async def __call__(self) -> Observation:
        try:
            rows = await self.client.resources()
            machines = machines_from_resources(self.source_id, rows)
        except asyncio.CancelledError:
            # Scheduler timeout is source loss as well. A late result must not supersede it.
            self.store.mark_source_unavailable(self.source_id, utc_now())
            raise
        except Exception as exc:
            from .adapters.proxmox import SourceUnavailable
            if not isinstance(exc, (SourceUnavailable, ValueError)):
                raise
            now = utc_now()
            self.store.mark_source_unavailable(self.source_id, now)
            return Observation(State.UNKNOWN, "source_unavailable", observed_at=now)
        now = utc_now()
        self.store.apply_inventory(self.source_id, [m.identity for m in machines], now,
            observations={m.identity.object_id: (m.actual_state, m.metrics) for m in machines})
        return Observation(State.OK, "inventory_received", {"objects": len(machines)}, now)
