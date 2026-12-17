"""Proxmox discovery probe, independent of Sentinel and the operator UI."""
import asyncio
from .adapters.proxmox import ProxmoxClient, SourceUnavailable, machines_from_resources, root_filesystem_metrics
from .models import Observation, State, utc_now
from .storage import Store


class ProxmoxDiscovery:
    def __init__(self, store: Store, source_id: str, client: ProxmoxClient, *, guest_fs_timeout: float = 0):
        self.store, self.source_id, self.client = store, source_id, client
        self.guest_fs_timeout = guest_fs_timeout

    async def _guest_filesystems(self, machines):
        # A missing or slow guest agent must not invalidate the cluster inventory.
        candidates = [m for m in machines if m.identity.kind == "qemu" and m.actual_state == "running"]
        if not candidates or len(candidates) > 32 or self.guest_fs_timeout <= 0:
            return
        semaphore = asyncio.Semaphore(4)

        async def read(machine):
            async with semaphore:
                try:
                    data = await self.client.guest_filesystems(machine.node, int(machine.identity.object_id.rsplit("/", 1)[-1]))
                    used, total = root_filesystem_metrics(data)
                    machine.metrics["filesystem_used_bytes"] = used
                    machine.metrics["filesystem_capacity_bytes"] = total
                except (SourceUnavailable, ValueError):
                    pass

        tasks = [asyncio.create_task(read(machine)) for machine in candidates]
        try:
            await asyncio.wait(tasks, timeout=self.guest_fs_timeout)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


    async def __call__(self) -> Observation:
        try:
            rows = await self.client.resources()
            machines = machines_from_resources(self.source_id, rows)
            await self._guest_filesystems(machines)
        except asyncio.CancelledError:
            # Scheduler timeout is source loss as well. A late result must not supersede it.
            self.store.mark_source_unavailable(self.source_id, utc_now())
            raise
        except Exception as exc:
            if not isinstance(exc, (SourceUnavailable, ValueError)):
                raise
            now = utc_now()
            self.store.mark_source_unavailable(self.source_id, now)
            return Observation(State.UNKNOWN, "source_unavailable", observed_at=now)
        now = utc_now()
        self.store.apply_inventory(self.source_id, [m.identity for m in machines], now,
            observations={m.identity.object_id: (m.actual_state, m.metrics) for m in machines})
        return Observation(State.OK, "inventory_received", {"objects": len(machines)}, now)
