import asyncio
import sqlite3
import time
import pytest
from fastapi.testclient import TestClient
from bms.config import Settings, load_settings
from bms.models import CheckSpec, Observation, State, utc_now
from bms.scheduler import Scheduler
from bms.storage import Store
from bms.web import create_app


def settings(tmp_path, **kwargs):
    return Settings(tmp_path / "bms.sqlite3", **kwargs)


def spec(key="a", obj="machine/100"):
    return CheckSpec(key, obj, .2, .1, 1)


def test_config_validation(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('database = "data/bms.sqlite3"\nconcurrency = 2\n')
    assert load_settings(path).database == tmp_path / "data/bms.sqlite3"
    path.write_text('database = "a"\nunknown = 1\n')
    with pytest.raises(ValueError): load_settings(path)
    with pytest.raises(ValueError): settings(tmp_path, concurrency=0)
    with pytest.raises(ValueError): settings(tmp_path, scheduler_tick=10, health_max_age=1)


def test_model_validation():
    with pytest.raises(ValueError): CheckSpec("bad id", "x", 1, 1, 2)
    with pytest.raises(ValueError): CheckSpec("a", "x", 1, 2, 3)
    with pytest.raises(ValueError): Observation(State.OK, "secret URL https://example.invalid")
    with pytest.raises(ValueError): Observation(State.OK, "ok", {"cpu": float("nan")})
    with pytest.raises(ValueError): Observation(State.OK, "ok", observed_at=float("inf"))


def test_persistence_freshness_and_retention(tmp_path):
    s = settings(tmp_path); db = Store(s.database); db.register(spec())
    assert db.current("a")["state"] == "UNKNOWN"
    now = utc_now(); db.record("a", Observation(State.OK, "healthy", {"disk": None}, now))
    db.record("a", Observation(State.CRITICAL, "old_failure", {}, now-10))
    assert db.current("a", now)["state"] == "OK"
    reopened = Store(s.database)
    assert reopened.current("a", now)["metrics"]["disk"] is None
    stale = reopened.current("a", now+2)
    assert stale["state"] == "STALE" and stale["last_state"] == "OK"
    assert reopened.retention(now+5, 1) == 2
    assert reopened.current("a", now)["state"] == "OK"
    with pytest.raises(ValueError): reopened.register(spec(obj="machine/101"))


def test_sample_limit_and_schema(tmp_path):
    db = Store(settings(tmp_path).database); db.register(spec()); now = utc_now()
    for i in range(5): db.record("a", Observation(State.OK, "healthy", {"value": i}, now+i))
    assert db.retention(now-1, 2) == 3
    with db.connection() as c:
        assert c.execute("SELECT count(*) FROM samples").fetchone()[0] == 2
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        c.execute("PRAGMA user_version=99")
    with pytest.raises(RuntimeError): Store(db.path)


def test_scheduler_concurrency_timeout_and_redaction(tmp_path, caplog):
    async def run():
        s = settings(tmp_path, concurrency=1, scheduler_tick=.05, health_max_age=1)
        db = Store(s.database); active=0; peak=0; calls=0
        async def slow():
            nonlocal active, peak, calls
            active+=1; peak=max(peak, active); calls+=1
            try: await asyncio.sleep(.5)
            finally: active-=1
            return Observation(State.OK, "healthy")
        overlapping=[]
        async def bad():
            overlapping.append(active)
            raise RuntimeError("token=do-not-log")
        scheduler = Scheduler(s, db, [(spec(), slow), (spec("b"), bad)])
        task=asyncio.create_task(scheduler.run())
        try:
            async with asyncio.timeout(5):
                while db.current("a")["reason"] != "probe_timeout" or db.current("b")["reason"] != "probe_error":
                    if task.done():
                        await task
                        raise AssertionError("scheduler stopped before both probes completed")
                    await asyncio.sleep(.01)
            assert scheduler.healthy()
            assert db.current("a")["reason"] == "probe_timeout"
            assert db.current("b")["reason"] == "probe_error"
            assert peak == 1 and calls >= 1 and overlapping and all(n == 0 for n in overlapping)
        finally:
            scheduler.stop(); await task
        assert not scheduler.healthy()
    asyncio.run(run())
    assert "do-not-log" not in caplog.text


def test_db_failure_is_not_healthy(tmp_path, monkeypatch):
    async def run():
        s=settings(tmp_path, scheduler_tick=.05, health_max_age=1); db=Store(s.database)
        scheduler=Scheduler(s,db,[])
        def fail(*args): raise sqlite3.OperationalError("write failure")
        monkeypatch.setattr(db,"heartbeat",fail)
        with pytest.raises(sqlite3.OperationalError): await scheduler.run()
        assert not scheduler.healthy()
    asyncio.run(run())


def test_duplicate_and_health_endpoint(tmp_path):
    s=settings(tmp_path, scheduler_tick=.05, health_max_age=1); db=Store(s.database)
    async def good(): return Observation(State.OK,"healthy")
    with pytest.raises(ValueError): Scheduler(s,db,[(spec(),good),(spec(),good)])
    scheduler=Scheduler(s,db,[])
    with TestClient(create_app(scheduler)) as client:
        for _ in range(20):
            res=client.get("/healthz")
            if res.status_code==200: break
            time.sleep(.02)
        assert res.status_code==200
        assert res.json()["monitoring_configured"] is False
        def pause_and_mark_stale():
            async def paused_tick():
                await scheduler.stop_event.wait()
            scheduler.tick=paused_tick
            scheduler.last_write_monotonic=time.monotonic()-10
        # Run on the scheduler loop so a concurrent tick cannot refresh the timestamp.
        client.portal.call(pause_and_mark_stale)
        assert client.get("/healthz").status_code==503
    assert not scheduler.healthy()


def test_failed_sample_write_fails_scheduler(tmp_path, monkeypatch):
    async def run():
        s=settings(tmp_path, scheduler_tick=.05, health_max_age=1); db=Store(s.database)
        async def good(): return Observation(State.OK, "healthy")
        scheduler=Scheduler(s,db,[(spec(),good)])
        def fail(*args): raise sqlite3.OperationalError("write failure")
        monkeypatch.setattr(db,"record",fail)
        with pytest.raises(sqlite3.OperationalError): await scheduler.run()
        assert not scheduler.healthy()
    asyncio.run(run())


def test_overdue_probe_blocks_health(tmp_path):
    async def run():
        s=settings(tmp_path, scheduler_tick=.05, health_max_age=1); db=Store(s.database)
        async def blocked():
            await asyncio.sleep(10)
            return Observation(State.OK,"healthy")
        scheduler=Scheduler(s, db, [(spec(),blocked)])
        scheduler.running=True
        await scheduler.tick()
        assert scheduler.healthy()
        scheduler.started["a"]-=2
        assert not scheduler.healthy()
        for task in scheduler.tasks.values(): task.cancel()
        await asyncio.gather(*scheduler.tasks.values(), return_exceptions=True)
    asyncio.run(run())
