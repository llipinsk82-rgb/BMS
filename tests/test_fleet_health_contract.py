"""Sentinel BS PR #13 disables /api/hosts by default: fleet health must be UNKNOWN and say so, never OK or 0."""
import asyncio
from datetime import datetime, timezone
import re

import httpx
from fastapi.testclient import TestClient

from bms.adapters.sentinel import SentinelPoll, SentinelSettings
from bms.config import PanelSettings, Settings
from bms.models import State, utc_now
from bms.runtime import build_scheduler
from bms.storage import Store
from bms.web import create_app

AUTH = ("operator", "synthetic-long-password")


def hub(inventory_status, seen):
    def handler(req):
        seen.append(req.url.path)
        if req.url.path == "/healthz":
            return httpx.Response(200, json={"ok": True, "service": "sentinel-bs-hub"})
        return httpx.Response(inventory_status, json={"detail": "not found"})
    return httpx.MockTransport(handler)


def build(tmp_path):
    p = tmp_path / "password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    cfg = SentinelSettings("fixture-sentinel", "https://fixture.invalid", tmp_path / "cred", expected_online=("agent-1",))
    store = Store(tmp_path / "db.sqlite")
    store.register(cfg.spec())
    settings = Settings(tmp_path / "db.sqlite", panel=PanelSettings("operator", p), sentinel=cfg)
    return cfg, store, build_scheduler(settings, store)


def poll(store, cfg, status, seen):
    return run(store, cfg, hub(status, seen))


def run(store, cfg, transport):
    """One poll, recorded the way the scheduler records it."""
    obs = asyncio.run(SentinelPoll(store, cfg, "synthetic", transport=transport)())
    store.record(cfg.source_id, obs)
    return obs


def text_of(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def page(scheduler, path):
    return TestClient(create_app(scheduler), base_url="https://fixture.invalid").get(path, auth=AUTH).text


def test_inventory_404_after_hub_hardening_is_unknown_not_ok(tmp_path):
    cfg, store, _ = build(tmp_path)
    seen = []
    obs = poll(store, cfg, 404, seen)
    assert seen == ["/healthz", "/api/hosts"]  # no other (e.g. scoped telemetry) route is tried as a substitute
    assert obs.state == State.UNKNOWN and obs.reason == "sentinel_inventory_unavailable"
    assert store.agents(cfg.source_id) == []


def test_previous_snapshot_is_not_reported_online_after_inventory_goes_404(tmp_path):
    from bms.panel import get_agents
    cfg, store, scheduler = build(tmp_path)
    store.apply_agent_snapshot(cfg.source_id, [dict(host_id="agent-1", hostname="h", actual_status="online",
                                                    agent_version=None, last_seen_at=utc_now())], utc_now() - 5)
    poll(store, cfg, 404, [])
    row = get_agents(scheduler, utc_now())[0]
    assert row["display_state"] == State.UNKNOWN and row["display_reason"] == "sentinel_source_unavailable"


def test_panel_states_fleet_health_is_unavailable(tmp_path):
    cfg, store, scheduler = build(tmp_path)
    poll(store, cfg, 404, [])
    body = text_of(page(scheduler, "/sentinel"))
    assert "Stan floty: NIEZNANY" in body and "/api/hosts" in body and "404" in body
    assert "Brak danych o agentach — to nie oznacza, że flota jest sprawna" in body
    assert "online" not in body.split("Agenci")[0].lower().split("sentinel — ")[-1]


def test_panel_without_any_poll_still_not_ok(tmp_path):
    _, _, scheduler = build(tmp_path)
    body = text_of(page(scheduler, "/sentinel"))
    assert "Stan floty: NIEZNANY, nie OK" in body


def test_healthy_inventory_shows_no_unavailable_notice(tmp_path):
    cfg, store, scheduler = build(tmp_path)

    def handler(req):
        if req.url.path == "/healthz":
            return httpx.Response(200, json={"ok": True, "service": "sentinel-bs-hub"})
        return httpx.Response(200, json=[{"host_id": "agent-1", "hostname": "h", "status": "online",
                                          "last_seen_at": datetime.now(timezone.utc).isoformat()}])
    assert run(store, cfg, httpx.MockTransport(handler)).state == State.OK
    assert "Stan floty: NIEZNANY" not in text_of(page(scheduler, "/sentinel"))


def test_guest_ram_telemetry_is_independent_of_unavailable_fleet_health(tmp_path):
    """Scoped RAM route keeps working while the fleet inventory is 404; both are shown honestly."""
    from dataclasses import replace
    import test_guest_memory as gm
    scheduler, store, _ = gm.build(tmp_path, vm_ram=.40, hosts=[gm.host(gm.UUID_VM, total=8 * gm.GiB, available=gm.GiB * 4 // 10)])
    cfg = SentinelSettings("fixture-sentinel", "https://fixture.invalid", tmp_path / "cred", expected_online=("agent-1",))
    store.register(cfg.spec())
    scheduler = build_scheduler(replace(scheduler.settings, sentinel=cfg), store)
    poll(store, cfg, 404, [])
    state, card = gm.detail(scheduler, gm.VM)
    assert state == "CRITICAL" and "RAM gościa 95% ≥ 90%" in card
    assert "Stan floty: NIEZNANY" in text_of(page(scheduler, "/sentinel"))
