import asyncio
from datetime import datetime,timezone
import httpx
import pytest
from bms.adapters.sentinel import SentinelSettings, SentinelPoll, normalize_agents, assess_agent
from bms.models import State, CheckSpec, utc_now
from bms.storage import Store
from bms.runtime import build_scheduler
from bms.config import Settings


@pytest.mark.parametrize("expected,actual,heartbeat,state,reason", [
    ("online", "online", 995, State.OK, "agent_online"),
    ("online", "offline", 995, State.CRITICAL, "agent_offline"),
    ("online", "online", 700, State.STALE, "agent_heartbeat_stale"),
    ("offline", "offline", 995, State.EXPECTED_OFFLINE, "expected_offline"),
    ("offline", "online", 995, State.WARNING, "agent_unexpected_online"),
    ("offline", "online", 700, State.STALE, "agent_heartbeat_stale"),
    ("offline", "reconnecting", 995, State.UNKNOWN, "agent_state_unknown"),
    ("pending", "online", 995, State.UNKNOWN, "policy_pending"),
])
def test_agent_actual_state_and_expectation_are_separate(tmp_path, expected, actual, heartbeat, state, reason):
    cfg=SentinelSettings("fixture", "https://fixture.invalid", tmp_path/"credential",
        expected_online=("one",) if expected=="online" else (),
        expected_offline=("one",) if expected=="offline" else ())
    agent=dict(host_id="one", actual_status=actual, last_seen_at=heartbeat)
    assert assess_agent(agent,cfg,1000,observed_at=999)==(state,reason)
    assert assess_agent(agent,cfg,1000,source_available=False,observed_at=999)[0]==State.UNKNOWN
    assert assess_agent(agent,cfg,1000,observed_at=700)[0]==State.STALE


def test_unexpected_online_has_readable_panel_reason():
    from bms.panel import reason
    assert "Agent online, oczekiwano offline" in reason("agent_unexpected_online")


def test_agent_snapshot_and_source_loss(tmp_path):
    cfg=SentinelSettings("fixture-sentinel","https://fixture.invalid",tmp_path/"credential",
                         expected_online=("fixture-1",),expected_offline=("fixture-2",))
    store=Store(tmp_path/"db.sqlite")
    store.register(cfg.spec())
    now=utc_now()
    stamp=datetime.fromtimestamp(now-10,timezone.utc).isoformat()
    rows=[dict(host_id="fixture-1",hostname="one",status="online",agent_version="1.2.3",last_seen_at=stamp),
          dict(host_id="fixture-2",hostname="two",status="offline",agent_version="1.0",last_seen_at=stamp)]
    async def run():
        fail=False
        requests=[]
        def handler(req):
            requests.append(req)
            if fail:
                return httpx.Response(503)
            if req.url.path=="/healthz":
                return httpx.Response(200,json={"ok":True,"service":"sentinel-bs-hub","protocol_version":1})
            return httpx.Response(200,json=rows)
        poll=SentinelPoll(store,cfg,"synthetic",transport=httpx.MockTransport(handler))
        assert (await poll()).state==State.OK
        items=store.agents(cfg.source_id)
        assert items[0]["agent_version"]=="1.2.3"
        assert assess_agent(items[0],cfg,utc_now(),observed_at=items[0]["observed_at"])[0]==State.OK
        assert assess_agent(items[1],cfg,utc_now(),observed_at=items[1]["observed_at"])[0]==State.EXPECTED_OFFLINE
        assert all(req.method=="GET" and req.url.host=="fixture.invalid" for req in requests)
        fail=True
        await asyncio.sleep(.001)
        assert (await poll()).state==State.UNKNOWN
        items=Store(store.path).agents(cfg.source_id)
        assert len(items)==2 and not items[0]["source_available"]
        assert assess_agent(items[0],cfg,utc_now(),source_available=False,observed_at=items[0]["observed_at"])[0]==State.UNKNOWN
    asyncio.run(run())


def test_agent_invalid_and_stale(tmp_path):
    cfg=SentinelSettings("fixture","https://fixture.invalid",tmp_path/"credential",expected_online=("one",))
    row=dict(host_id="one",hostname="fixture",status="online",agent_version="v1",last_seen_at="bad")
    a=normalize_agents([row])[0]
    assert assess_agent(a,cfg,1000,observed_at=999)[0]==State.STALE
    with pytest.raises(ValueError):
        normalize_agents([row,row])
    with pytest.raises(ValueError):
        SentinelSettings("fixture","http://fixture.invalid",tmp_path/"credential")


def test_missing_credentials_does_not_require_other_sources(tmp_path):
    cfg=SentinelSettings("fixture","https://fixture.invalid",tmp_path/"missing")
    s=Settings(tmp_path/"db.sqlite",sentinel=cfg)
    store=Store(s.database)
    scheduler=build_scheduler(s,store)
    spec,probe=scheduler.checks["fixture"]
    asyncio.run(scheduler._execute(spec,probe))
    assert store.current("fixture")["state"]=="UNKNOWN"
    assert store.agents("fixture")==[]


def test_fleet_transport_is_scoped_and_never_follows_redirects(tmp_path):
    cfg = SentinelSettings("fleet", "https://fixture.invalid", tmp_path / "token",
                           inventory_transport="fleet", expected_online=("one",))
    store = Store(tmp_path / "db")
    store.register(cfg.spec())
    token = "bms_fleet_" + "F" * 43
    requests = []
    fail = False

    def respond(req):
        requests.append(req)
        assert req.method == "GET"
        assert req.url.path == "/api/bms/v1/fleet"
        assert req.url.host == "fixture.invalid"
        assert req.headers["Authorization"] == "Bearer " + token
        if fail:
            return httpx.Response(302, headers={"Location": "https://other.invalid"})
        return httpx.Response(200, json=[dict(host_id="one", hostname="one", status="disabled")])

    async def run():
        nonlocal fail
        poll = SentinelPoll(store, cfg, token, transport=httpx.MockTransport(respond))
        assert (await poll()).state == State.OK
        row = store.agents(cfg.source_id)[0]
        assert assess_agent(row, cfg, utc_now(), observed_at=row["observed_at"]) == (State.EXPECTED_OFFLINE, "agent_disabled")
        fail = True
        assert (await poll()).state == State.UNKNOWN
        assert not store.agents(cfg.source_id)[0]["source_available"]
        for invalid in ("operator", "bms_" + "T" * 43, "bms_fleet_short"):
            assert (await SentinelPoll(store, cfg, invalid, transport=httpx.MockTransport(respond))()).reason == "source_credentials_unavailable"
        assert len(requests) == 2
    asyncio.run(run())
