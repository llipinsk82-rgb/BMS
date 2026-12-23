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
    with TestClient(create_app(scheduler), base_url="https://fixture.invalid") as client:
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
    with TestClient(create_app(scheduler), base_url="https://fixture.invalid") as client:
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


def test_settings_lists_failed_and_uncertain_notifications_read_only(tmp_path):
    password = tmp_path / "password"
    password.write_text("fixture-password-long-enough")
    password.chmod(0o600)
    cfg = Settings(tmp_path / "db", panel=PanelSettings("operator", password),
                   sentinel=SentinelSettings("fixture", "https://fixture.invalid", tmp_path / "token"))
    store = Store(cfg.database)
    scheduler = build_scheduler(cfg, store)
    auth = ("operator", "fixture-password-long-enough")
    with TestClient(create_app(scheduler), base_url="https://fixture.invalid") as client:
        assert "outbox-lista" not in client.get("/settings", auth=auth).text  # nothing to list
        with store.connection() as db:
            db.execute("INSERT INTO incidents(id,check_id,opened_at,last_seen_at,closed_at,state,reason) "
                       "VALUES (1,'fixture',1000,1000,2000,'CRITICAL','x'),(2,'fixture',3000,3000,NULL,'CRITICAL','<b>y</b>')")
            db.execute("INSERT INTO notification_outbox(incident_id,event,created_at,state,attempts,next_attempt) VALUES "
                       "(1,'OPEN',1000,'FAILED',1,1000),(2,'OPEN',3000,'UNCERTAIN',1,3000),(2,'RECOVERY',3100,'SENT',1,3100)")
        text = client.get("/settings", auth=auth).text
        assert 'id="outbox-lista"' in text and "przyczyna nie jest zapisywana" in text and "wynik wysyłki nieznany" in text
        assert text.count(" · Telegram · fixture · ") == 2  # SENT row is not listed
        assert "<b>y</b>" not in text and "To tylko licznik" in text and "nie są wysyłane ponownie" in text
        assert "<script" not in text
        assert 'action="/operator-resend' not in text
    assert [r["state"] for r in __import__("bms.panel", fromlist=["x"]).outbox_recent(scheduler)] == ["UNCERTAIN", "FAILED"]
