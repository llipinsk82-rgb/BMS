import asyncio
from datetime import datetime, timezone
import json
import re

from fastapi.testclient import TestClient
import httpx
import pytest

from bms.adapters.sentinel import SentinelPoll, SentinelSettings
from bms.config import Settings
from bms.incidents import IncidentPolicy
from bms.models import State
from bms.runtime import build_scheduler
from bms.storage import Store
from bms.panel import PanelSettings
from bms.web import create_app


def test_mcp_inventory_session_and_source_loss(tmp_path):
    cfg = SentinelSettings("fixture", "https://fixture.invalid", tmp_path / "token",
                           expected_online=("agent-1",), inventory_transport="mcp")
    store = Store(tmp_path / "db")
    calls = []
    fail = False
    stamp = datetime.now(timezone.utc).isoformat()

    def handler(req):
        calls.append(req)
        assert req.url.host == "fixture.invalid"
        assert req.url.path == "/mcp"
        assert req.headers["authorization"] == "Bearer fixture-token"
        if req.method == "DELETE":
            return httpx.Response(204)
        payload = json.loads(req.content)
        if payload["method"] == "initialize":
            return httpx.Response(200, headers={"Mcp-Session-Id": "fixture-session"},
                                  json={"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}})
        assert req.headers["mcp-session-id"] == "fixture-session"
        if payload["method"] == "notifications/initialized":
            return httpx.Response(202)
        assert payload["params"] == {"name": "hosts_list", "arguments": {"verbose": False}}
        if fail:
            return httpx.Response(403)
        result = {"structuredContent": {"result": [{"host_id": "agent-1", "label": "Fixture",
                  "status": "online", "last_seen_at": stamp, "agent_version": "1.2"}]}}
        event = json.dumps({"jsonrpc": "2.0", "id": 2, "result": result})
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=("event: message\r\ndata: " + event + "\r\n\r\n").encode())

    poll = SentinelPoll(store, cfg, "fixture-token", transport=httpx.MockTransport(handler))
    assert asyncio.run(poll()).state == State.OK
    assert store.agents("fixture")[0]["hostname"] == "Fixture"
    assert calls[-1].method == "DELETE"
    fail = True
    assert asyncio.run(poll()).state == State.UNKNOWN
    assert not store.agents("fixture")[0]["source_available"]


def test_mcp_rejects_wrong_tool_payload_and_redirect(tmp_path):
    cfg = SentinelSettings("fixture", "https://fixture.invalid", tmp_path / "token", inventory_transport="mcp")
    store = Store(tmp_path / "db")
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(302, headers={"location": "https://other.invalid/mcp"})
    result = asyncio.run(SentinelPoll(store, cfg, "fixture-token", transport=httpx.MockTransport(handler))())
    assert result.state == State.UNKNOWN
    assert len(calls) == 1


def test_operator_settings_validate_persist_and_apply(tmp_path):
    cfg = Settings(tmp_path / "db", sentinel=SentinelSettings("fixture", "https://fixture.invalid", tmp_path / "token"))
    store = Store(cfg.database)
    scheduler = build_scheduler(cfg, store)
    data = {"policies": {"fixture": {"enabled": True, "failures": 4, "recoveries": 2,
            "dependencies": [], "maintenance_until": 0, "interval": 70}},
            "agents": {"agent-1": "offline"}, "retention_days": 14}
    scheduler.apply_operator_settings(data, persist=True)
    assert scheduler.incident_policies["fixture"].failures == 4
    assert scheduler.checks["fixture"][0].interval == 70
    restored = build_scheduler(cfg, Store(cfg.database))
    assert restored.operator_settings == data
    assert restored.incident_policies["fixture"] == IncidentPolicy("fixture", failures=4)
    data["policies"]["fixture"]["dependencies"] = ["fixture"]
    with pytest.raises(ValueError):
        restored.apply_operator_settings(data, persist=True)
    assert build_scheduler(cfg, Store(cfg.database)).operator_settings["policies"]["fixture"]["dependencies"] == []


def test_panel_forms_auth_csrf_and_retention(tmp_path):
    password = tmp_path / "password"
    password.write_text("fixture-password-long-enough")
    password.chmod(0o600)
    cfg = Settings(tmp_path / "db", panel=PanelSettings("operator", password))
    scheduler = build_scheduler(cfg, Store(cfg.database))
    auth = ("operator", "fixture-password-long-enough")
    with TestClient(create_app(scheduler), base_url="https://fixture.invalid", headers={"origin": "https://fixture.invalid"}) as client:
        assert client.post("/operator-retention", data={"days": "14"}).status_code == 401
        page = client.get("/settings", auth=auth)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        assert client.post("/operator-retention", auth=auth, data={"csrf": "bad", "days": "14"}).status_code == 403
        assert client.post("/operator-retention", auth=auth, headers={"origin": "https://other.invalid"},
                           data={"csrf": csrf, "days": "14"}).status_code == 403
        assert client.post("/operator-retention", auth=auth, data={"csrf": csrf, "days": "0"}).status_code == 400
        assert client.post("/operator-retention", auth=auth, data={"csrf": csrf, "days": "14"},
                           follow_redirects=False).status_code == 303
        assert scheduler.operator_settings["retention_days"] == 14


def test_policy_forms_and_agent_policy_require_current_identity(tmp_path):
    password = tmp_path / "password"
    password.write_text("fixture-password-long-enough")
    password.chmod(0o600)
    cfg = Settings(tmp_path / "db", panel=PanelSettings("operator", password),
                   sentinel=SentinelSettings("fixture", "https://fixture.invalid", tmp_path / "token"))
    store = Store(cfg.database)
    scheduler = build_scheduler(cfg, store)
    auth = ("operator", "fixture-password-long-enough")
    with TestClient(create_app(scheduler), base_url="https://fixture.invalid", headers={"origin": "https://fixture.invalid"}) as client:
        page = client.get("/settings", auth=auth)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        form = dict(csrf=csrf, check_id="fixture", enabled="1", interval="70",
                    failures="4", recoveries="2", dependencies="", until="")
        assert client.post("/operator-policy", auth=auth, data=form, follow_redirects=False).status_code == 303
        assert scheduler.incident_policies["fixture"].failures == 4
        assert client.post("/operator-policy", auth=auth, data=dict(form, dependencies="fixture")).status_code == 400
        assert client.post("/operator-agent", auth=auth, data=dict(csrf=csrf, host_id="missing", state="online")).status_code == 400
        from bms.models import utc_now
        store.apply_agent_snapshot("fixture", [{"host_id": "agent-1", "hostname": "Fixture",
                                   "actual_status": "offline", "agent_version": None,
                                   "last_seen_at": None}], utc_now())
        assert client.post("/operator-agent", auth=auth, data=dict(csrf=csrf, host_id="agent-1", state="offline"),
                           follow_redirects=False).status_code == 303
        assert "Offline oczekiwany" in client.get("/settings", auth=auth).text


def test_every_post_form_rejects_a_missing_origin(tmp_path):
    password = tmp_path / "password"
    password.write_text("fixture-password-long-enough")
    password.chmod(0o600)
    cfg = Settings(tmp_path / "db", panel=PanelSettings("operator", password),
                   sentinel=SentinelSettings("fixture", "https://fixture.invalid", tmp_path / "token"))
    scheduler = build_scheduler(cfg, Store(cfg.database))
    auth = ("operator", "fixture-password-long-enough")
    with TestClient(create_app(scheduler), base_url="https://fixture.invalid") as client:  # no default Origin
        csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/settings", auth=auth).text).group(1)
        forms = {
            "/operator-retention": {"days": "14"},
            "/operator-policy": dict(check_id="fixture", enabled="1", interval="70", failures="4",
                                     recoveries="2", dependencies="", until=""),
            "/operator-agent": {"host_id": "agent-1", "state": "online"},
            "/operator-telegram-test": {},
            "/machine-policy": {"object_id": "fixture/qemu/1", "expected_state": "running"},
        }
        for path, fields in forms.items():
            data = dict(fields, csrf=csrf)
            assert client.post(path, auth=auth, data=data).status_code == 403, path
            assert client.post(path, auth=auth, data=data, headers={"origin": "null"}).status_code == 403, path
            assert client.post(path, auth=auth, data=data, headers={"origin": "https://fixture.invalid:444"}).status_code == 403, path
        assert scheduler.operator_settings["retention_days"] is None
        assert client.post("/operator-retention", auth=auth, data={"csrf": csrf, "days": "14"},
                           headers={"origin": "https://fixture.invalid"}, follow_redirects=False).status_code == 303
