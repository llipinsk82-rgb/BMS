import asyncio

import httpx
import pytest

from bms.adapters.proxmox import ProxmoxClient, root_filesystem_metrics
from bms.config import ProxmoxSettings
from bms.discovery import ProxmoxDiscovery
from bms.storage import Store


def test_root_filesystem_does_not_sum_mountpoints():
    root = {"mountpoint": "/", "used-bytes": 42, "total-bytes": 100}
    extra = {"mountpoint": "/data", "used-bytes": 900, "total-bytes": 1000}
    assert root_filesystem_metrics({"result": [extra, root]}) == (42, 100)
    for invalid in ({}, {"result": [extra]}, {"result": [root, root]},
                    {"result": [dict(root, **{"used-bytes": 101})]},
                    {"result": [dict(root, **{"total-bytes": 0})]}):
        assert root_filesystem_metrics(invalid) == (None, None)


def test_guest_filesystem_opt_in_and_partial_failure(tmp_path):
    resources = [
        {"type": "qemu", "node": "fixture", "vmid": n, "status": status,
         "disk": 0, "maxdisk": 1000}
        for n, status in [(731, "running"), (732, "running"), (733, "stopped")]
    ]
    calls = []
    async def run():
        def handler(req):
            calls.append(req.url.path)
            assert req.method == "GET"
            if req.url.path.endswith("/cluster/resources"):
                return httpx.Response(200, json={"data": resources})
            if "/731/" in req.url.path:
                return httpx.Response(200, json={"data": {"result": [
                    {"mountpoint": "/", "used-bytes": 20, "total-bytes": 80}]}})
            return httpx.Response(403)
        store = Store(tmp_path / "db")
        async with ProxmoxClient("https://fixture.invalid", "u", "t",
                                 transport=httpx.MockTransport(handler)) as client:
            await ProxmoxDiscovery(store, "pve", client)()
            assert len(calls) == 1
            result = await ProxmoxDiscovery(store, "pve", client, guest_fs_timeout=1)()
            assert result.state == "OK"
            rows = {r["object_id"]: r["metrics"] for r in store.inventory("pve")}
            assert rows["pve/qemu/731"]["filesystem_used_bytes"] == 20
            assert rows["pve/qemu/731"]["filesystem_capacity_bytes"] == 80
            assert rows["pve/qemu/731"]["virtual_disk_capacity_bytes"] == 1000
            assert rows["pve/qemu/732"]["filesystem_used_bytes"] is None
            assert rows["pve/qemu/733"]["filesystem_used_bytes"] is None
            assert not any("/733/" in p for p in calls)
            assert any(p.endswith("/731/agent/get-fsinfo") for p in calls)
    asyncio.run(run())


def test_guest_filesystem_slow_endpoint_does_not_erase_discovery(tmp_path):
    async def handler(req):
        if req.url.path.endswith("/cluster/resources"):
            return httpx.Response(200, json={"data": [
                {"type": "qemu", "node": "fixture", "vmid": 731, "status": "running"}]})
        await asyncio.sleep(10)
        raise AssertionError("slow request should have been cancelled")
    async def run():
        store = Store(tmp_path / "db")
        async with ProxmoxClient("https://fixture.invalid", "u", "t",
                                 transport=httpx.MockTransport(handler)) as client:
            result = await ProxmoxDiscovery(store, "pve", client, guest_fs_timeout=0.05)()
        assert result.state == "OK"
        assert store.inventory("pve")[0]["metrics"]["filesystem_used_bytes"] is None
    asyncio.run(run())


def test_guest_fs_config_validation(tmp_path):
    args = dict(source_id="pve", origin="https://fixture.invalid",
                token_id="u", token_file=tmp_path / "token")
    assert not ProxmoxSettings(**args).guest_filesystem_enabled
    with pytest.raises(ValueError):
        ProxmoxSettings(**args, guest_filesystem_enabled="true")
