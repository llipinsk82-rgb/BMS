import asyncio
from datetime import datetime,timezone
import httpx
import pytest
from bms.adapters.sentinel import SentinelSettings, SentinelPoll, normalize_agents, assess_agent
from bms.models import State, CheckSpec, utc_now
from bms.storage import Store
from bms.runtime import build_scheduler
from bms.config import Settings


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
