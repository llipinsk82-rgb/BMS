"""Scoped Sentinel BS telemetry API (GET /api/bms/v1/hosts/{host_id}/telemetry): fixtures only."""
import asyncio
from datetime import datetime, timezone
import json
import logging
import ssl

import httpx
import pytest

from bms.adapters.guest_telemetry import GuestTelemetryPoll, GuestTelemetrySettings, parse_telemetry
from bms.adapters.sentinel import SentinelPoll, SentinelSettings
from bms.config import Settings
from bms.models import State, utc_now
from bms.runtime import build_scheduler
from bms.storage import Store

GiB=1024**3
VM,CT="fixture/qemu/801","fixture/lxc/901"
U1,U2="00000000-0000-0000-0000-0000000000a1","00000000-0000-0000-0000-0000000000a2"
TOKEN="bms_"+"A"*43


def iso(ts):
    return datetime.fromtimestamp(ts,timezone.utc).isoformat()


def body(*,total=8*GiB,available=6*GiB,os_name="Debian GNU/Linux",age=5,now=None):
    now=now or utc_now()
    return {"memory_total_bytes":total,"memory_available_bytes":available,"os_name":os_name,"telemetry_updated_at":iso(now-age)}


def setup(tmp_path,handler,hosts=((VM,U1),(CT,U2))):
    cfg=GuestTelemetrySettings("fixture-guest-telemetry","https://fixture.invalid",tmp_path/"token",guest_hosts=hosts)
    store=Store(tmp_path/"db.sqlite")
    store.register(cfg.spec())
    requests=[]
    def wrapped(req):
        requests.append(req)
        return handler(req)
    poll=GuestTelemetryPoll(store,cfg,TOKEN,transport=httpx.MockTransport(wrapped))
    return cfg,store,poll,requests


def by_host(mapping):
    def handler(req):
        return mapping[req.url.path.split("/")[5]](req) if callable(mapping[req.url.path.split("/")[5]]) else mapping[req.url.path.split("/")[5]]
    return handler


def run(poll):
    return asyncio.run(poll())


# ---------------------------------------------------------------- valid

def test_valid_responses_are_stored_get_only_with_bearer_and_exact_route(tmp_path):
    now=utc_now()
    cfg,store,poll,requests=setup(tmp_path,lambda r:httpx.Response(200,json=body(total=4*GiB,available=GiB,now=now)))
    obs=run(poll)
    assert obs.state==State.OK and obs.reason=="guest_telemetry_received" and obs.metrics["received"]==2
    assert [r.method for r in requests]==["GET","GET"]
    assert [r.url.path for r in requests]==[f"/api/bms/v1/hosts/{U1}/telemetry",f"/api/bms/v1/hosts/{U2}/telemetry"]
    assert all(r.headers["authorization"]=="Bearer "+TOKEN and not r.url.query for r in requests)
    rows={a["host_id"]:a for a in store.agents(cfg.source_id)}
    assert rows[U1]["memory"]["total"]==4*GiB and rows[U1]["memory"]["swap_total"] is None and rows[U1]["source_available"]
    samples=store.object_history("guest_memory",now-3600)
    assert sorted((s["object_id"],round(s["ram"])) for s in samples)==[(CT,75),(VM,75)]
    run(poll)  # identical measurement is not duplicated
    assert len(store.object_history("guest_memory",now-3600))==2


def test_offline_host_returns_last_sample_which_is_judged_by_age(tmp_path):
    cfg,store,poll,_=setup(tmp_path,lambda r:httpx.Response(200,json=body(age=3600)),hosts=((VM,U1),))
    assert run(poll).state==State.OK
    assert store.object_history("guest_memory",0)==[]  # stale sample never becomes a "fresh" history point


# ---------------------------------------------------------------- stale / missing

def test_stale_sample_gives_no_guest_reading(tmp_path):
    from bms.guest_memory import guest_reading
    cfg,store,poll,_=setup(tmp_path,lambda r:httpx.Response(200,json=body(age=900)),hosts=((VM,U1),))
    run(poll)
    agent=store.agents(cfg.source_id)[0]
    assert guest_reading(agent,utc_now(),cfg.guest_memory_max_age)==(None,"guest_memory_stale")


@pytest.mark.parametrize("payload",[
    dict(memory_total_bytes=None,memory_available_bytes=None,os_name=None,telemetry_updated_at=None),
    dict(memory_total_bytes=None,memory_available_bytes=5,os_name="Debian",telemetry_updated_at="2026-01-01T00:00:00Z"),
])
def test_null_values_are_missing_not_zero(tmp_path,payload):
    cfg,store,poll,_=setup(tmp_path,lambda r:httpx.Response(200,json=payload),hosts=((VM,U1),))
    obs=run(poll)
    assert obs.state==State.UNKNOWN and obs.reason=="guest_telemetry_missing"
    assert store.agents(cfg.source_id)==[] and store.object_history("guest_memory",0)==[]


def test_unknown_or_unlisted_host_404_is_missing_for_that_guest_only(tmp_path):
    now=utc_now()
    h=by_host({U1:httpx.Response(200,json=body(now=now)),U2:httpx.Response(404,json={"detail":"Not Found"})})
    cfg,store,poll,_=setup(tmp_path,h)
    obs=run(poll)
    assert obs.state==State.OK and obs.metrics["missing"]==1
    assert [a["host_id"] for a in store.agents(cfg.source_id)]==[U1]


def test_previous_data_is_dropped_when_host_disappears(tmp_path):
    answers=[httpx.Response(200,json=body()),httpx.Response(404)]
    cfg,store,poll,_=setup(tmp_path,lambda r:answers[0],hosts=((VM,U1),))
    run(poll)
    assert len(store.agents(cfg.source_id))==1
    answers[0]=answers[1]
    assert run(poll).reason=="guest_telemetry_missing" and store.agents(cfg.source_id)==[]


# ---------------------------------------------------------------- unauthorized / errors

@pytest.mark.parametrize("status",[401,403])
def test_unauthorized_stops_polling_and_marks_source_unavailable(tmp_path,status):
    cfg,store,poll,requests=setup(tmp_path,lambda r:httpx.Response(status,json={"detail":"x"}))
    obs=run(poll)
    assert obs.state==State.UNKNOWN and obs.reason=="guest_telemetry_unauthorized"
    assert len(requests)==1  # credential is not sent to the remaining hosts
    assert store.current(cfg.source_id) is not None


def test_unauthorized_keeps_old_rows_marked_unavailable(tmp_path):
    from bms.guest_memory import guest_reading
    answers=[httpx.Response(200,json=body())]
    cfg,store,poll,_=setup(tmp_path,lambda r:answers[0],hosts=((VM,U1),))
    run(poll)
    answers[0]=httpx.Response(401)
    run(poll)
    agent=store.agents(cfg.source_id)[0]
    assert guest_reading(agent,utc_now(),180)==(None,"guest_memory_source_unavailable")


@pytest.mark.parametrize("status",[500,503,302,301,429])
def test_http_errors_and_redirects_are_not_followed(tmp_path,status):
    def handler(req):
        return httpx.Response(status,headers={"location":"https://elsewhere.invalid/"})
    cfg,store,poll,requests=setup(tmp_path,handler,hosts=((VM,U1),))
    obs=run(poll)
    assert obs.state==State.UNKNOWN and obs.reason=="guest_telemetry_unavailable"
    assert len(requests)==1 and all(r.url.host=="fixture.invalid" for r in requests)


def test_transport_failure_is_unavailable(tmp_path):
    def handler(req):
        raise httpx.ConnectError("boom "+TOKEN)
    cfg,store,poll,_=setup(tmp_path,handler)
    obs=run(poll)
    assert obs.state==State.UNKNOWN and obs.reason=="guest_telemetry_unavailable" and TOKEN not in repr(obs)


# ---------------------------------------------------------------- malformed

@pytest.mark.parametrize("raw",[
    b"not json",b"[]",b"null",b"{}",b'{"memory_total_bytes":1}',
    json.dumps(dict(memory_total_bytes="8",memory_available_bytes=1,os_name="Debian",telemetry_updated_at="2026-01-01T00:00:00Z")).encode(),
    json.dumps(dict(memory_total_bytes=True,memory_available_bytes=1,os_name="Debian",telemetry_updated_at="x")).encode(),
    json.dumps(dict(memory_total_bytes=1.5,memory_available_bytes=1,os_name="Debian",telemetry_updated_at="x")).encode(),
    json.dumps(dict(memory_total_bytes=1,memory_available_bytes=1,os_name=5,telemetry_updated_at="x")).encode(),
    b"\xff\xfe",b"x"*10000,
])
def test_malformed_body_never_becomes_a_reading(tmp_path,raw):
    cfg,store,poll,_=setup(tmp_path,lambda r:httpx.Response(200,content=raw),hosts=((VM,U1),))
    obs=run(poll)
    assert obs.state==State.UNKNOWN and obs.reason=="guest_telemetry_unavailable"
    assert store.agents(cfg.source_id)==[] and store.object_history("guest_memory",0)==[]


def test_inconsistent_numbers_and_bad_timestamps_are_no_data():
    assert parse_telemetry(dict(body(),memory_available_bytes=9*GiB)) is None  # available > total
    assert parse_telemetry(dict(body(),memory_total_bytes=0,memory_available_bytes=0)) is None
    m=parse_telemetry(dict(body(),telemetry_updated_at="garbage"))
    assert m["measured_at"] is None  # stale downstream
    assert parse_telemetry(dict(body(),extra="ignored"))["total"]==8*GiB


def test_one_malformed_host_does_not_hide_the_valid_one(tmp_path):
    h=by_host({U1:httpx.Response(200,json=body()),U2:httpx.Response(200,content=b"garbage")})
    cfg,store,poll,_=setup(tmp_path,h)
    obs=run(poll)
    assert obs.state==State.WARNING and obs.reason=="guest_telemetry_partial"
    assert [a["host_id"] for a in store.agents(cfg.source_id)]==[U1]


# ---------------------------------------------------------------- transport security and secrecy

def test_https_verification_enabled_redirects_disabled_no_env(tmp_path,monkeypatch):
    seen={}
    real=httpx.AsyncClient
    def spy(*a,**k):
        seen.update(k)
        return real(*a,**k)
    monkeypatch.setattr("bms.adapters.guest_telemetry.httpx.AsyncClient",spy)
    cfg,store,poll,_=setup(tmp_path,lambda r:httpx.Response(200,json=body()),hosts=((VM,U1),))
    run(poll)
    ctx=seen["verify"]
    assert isinstance(ctx,ssl.SSLContext) and ctx.check_hostname is True and ctx.verify_mode==ssl.CERT_REQUIRED
    assert seen["follow_redirects"] is False and seen["trust_env"] is False and seen["base_url"].startswith("https://")


@pytest.mark.parametrize("token",["","bms_short","Bearer "+TOKEN,TOKEN+"\n"+"x","sentinel-"+"A"*43,TOKEN+"A","bms_"+"!"*43])
def test_token_format_is_enforced_before_any_request(tmp_path,token):
    cfg=GuestTelemetrySettings("s","https://fixture.invalid",tmp_path/"t",guest_hosts=((VM,U1),))
    with pytest.raises(ValueError):
        GuestTelemetryPoll(Store(tmp_path/"db.sqlite"),cfg,token)


def test_bearer_never_reaches_logs_or_stored_data(tmp_path,caplog):
    caplog.set_level(logging.DEBUG)
    for status in (200,401,500):
        sub=tmp_path/str(status); sub.mkdir()
        cfg,store,poll,_=setup(sub,lambda r,s=status:httpx.Response(s,json=body()),hosts=((VM,U1),))
        assert TOKEN not in repr(run(poll))
        assert TOKEN not in (sub/"db.sqlite").read_bytes().decode("latin-1")
    assert TOKEN not in caplog.text


# ---------------------------------------------------------------- separation from fleet health / runtime

def test_fleet_health_poll_no_longer_carries_guest_memory_and_ignores_telemetry_route(tmp_path):
    cfg=SentinelSettings("fixture-sentinel","https://fixture.invalid",tmp_path/"credential")
    store=Store(tmp_path/"db.sqlite"); store.register(cfg.spec())
    paths=[]
    def handler(req):
        paths.append(req.url.path)
        if req.url.path=="/healthz":
            return httpx.Response(200,json={"ok":True,"service":"sentinel-bs-hub"})
        return httpx.Response(200,json=[{"host_id":"agent-vm","hostname":"h","status":"online","last_seen_at":iso(utc_now()),
                                          "telemetry":{"memory_total_bytes":GiB,"memory_available_bytes":GiB//2}}])
    assert asyncio.run(SentinelPoll(store,cfg,"synthetic",transport=httpx.MockTransport(handler))()).state==State.OK
    assert paths==["/healthz","/api/hosts"] and "memory" not in store.agents(cfg.source_id)[0]
    assert store.object_history("guest_memory",0)==[]


def test_scheduler_registers_separate_check_and_missing_credential_is_unknown(tmp_path):
    cfg=GuestTelemetrySettings("fixture-guest-telemetry","https://fixture.invalid",tmp_path/"missing",guest_hosts=((VM,U1),))
    sentinel=SentinelSettings("fixture-sentinel","https://fixture.invalid",tmp_path/"missing-fleet")
    scheduler=build_scheduler(Settings(tmp_path/"db.sqlite",sentinel=sentinel,guest_telemetry=cfg),Store(tmp_path/"db.sqlite"))
    assert {"fixture-sentinel","fixture-guest-telemetry"}<=set(scheduler.checks)
    obs=asyncio.run(scheduler.checks["fixture-guest-telemetry"][1]())
    assert obs.state==State.UNKNOWN and obs.reason=="source_credentials_unavailable"


def test_fleet_health_refuses_scoped_credential(tmp_path):
    cfg = SentinelSettings("fixture-sentinel", "https://fixture.invalid", tmp_path / "fleet")
    store = Store(tmp_path / "db.sqlite")

    def unexpected_request(request):
        pytest.fail("Fleet source tried to send the scoped credential")

    poll = SentinelPoll(store, cfg, TOKEN, transport=httpx.MockTransport(unexpected_request))
    assert run(poll).reason == "source_credentials_unavailable"
