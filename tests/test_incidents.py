from dataclasses import replace
import pytest
from bms.incidents import IncidentPolicy, validate_policies
from bms.models import CheckSpec, Observation, State
from bms.storage import Store


def make_store(tmp_path):
    s=Store(tmp_path/"db.sqlite")
    for key in ("host","app"):
        s.register(CheckSpec(key,key,30,5,120))
    return s


def record(s,p,state,t,reason="fixture_result"):
    s.record(p.check_id,Observation(state,reason,observed_at=t),incident_policy=p)


def rows(s,table):
    assert table in ("incidents","incident_events","notification_outbox")
    with s.connection() as db:
        return [dict(r) for r in db.execute("SELECT * FROM "+table+" ORDER BY id")]


def test_transient_restart_recovery_and_dedup(tmp_path):
    s=make_store(tmp_path)
    p=IncidentPolicy("app")
    record(s,p,State.CRITICAL,100)
    record(s,p,State.OK,101)
    assert rows(s,"incidents")==[]
    for t in (102,103):
        record(s,p,State.CRITICAL,t)
    s=Store(s.path)
    record(s,p,State.CRITICAL,104)
    record(s,p,State.CRITICAL,104)
    record(s,p,State.CRITICAL,105)
    assert len(rows(s,"incidents"))==1 and len(rows(s,"notification_outbox"))==1
    with s.connection() as db:
        db.execute("UPDATE notification_outbox SET state='SENT'")
    record(s,p,State.OK,106)
    record(s,p,State.UNKNOWN,107)
    record(s,p,State.OK,108)
    assert rows(s,"incidents")[0]["closed_at"] is None
    record(s,p,State.OK,109)
    assert rows(s,"incidents")[0]["closed_at"]==109
    assert [r["event"] for r in rows(s,"notification_outbox")]==["OPEN","RECOVERY"]


def test_maintenance_recheck_and_obsolete_alert(tmp_path):
    s=make_store(tmp_path)
    p=IncidentPolicy("app",failures=1,recoveries=1,maintenance_until=110)
    record(s,p,State.CRITICAL,100)
    assert rows(s,"incidents")[0]["suppressed_by"]=="maintenance"
    assert rows(s,"notification_outbox")==[]
    record(s,p,State.CRITICAL,111)
    assert rows(s,"notification_outbox")[0]["event"]=="OPEN"
    record(s,p,State.OK,112)
    assert rows(s,"notification_outbox")[0]["state"]=="CANCELLED"
    assert len(rows(s,"notification_outbox"))==1


def test_confirmed_dependency_suppression(tmp_path):
    s=make_store(tmp_path)
    parent=IncidentPolicy("host",failures=1,recoveries=1)
    child=IncidentPolicy("app",failures=1,dependencies=("host",))
    record(s,parent,State.CRITICAL,100)
    record(s,child,State.CRITICAL,101)
    assert len(rows(s,"incidents"))==2
    assert rows(s,"incidents")[1]["suppressed_by"]=="host"
    assert len(rows(s,"notification_outbox"))==1
    record(s,parent,State.OK,102)
    record(s,child,State.CRITICAL,103)
    assert rows(s,"incidents")[1]["suppressed_by"] is None
    assert len(rows(s,"notification_outbox"))==2


def test_unknown_offline_do_not_open(tmp_path):
    s=make_store(tmp_path)
    p=IncidentPolicy("app",failures=1)
    for t,state in enumerate((State.UNKNOWN,State.STALE,State.EXPECTED_OFFLINE,State.MAINTENANCE),100):
        record(s,p,state,t)
    assert rows(s,"incidents")==[]


def test_policy_validation():
    with pytest.raises(ValueError):
        validate_policies([IncidentPolicy("app",dependencies=("host",)),
                           IncidentPolicy("host",dependencies=("app",))],{"app","host"})
    with pytest.raises(ValueError):
        validate_policies([IncidentPolicy("app",dependencies=("missing",))],{"app"})


def test_queue_limit_preserves_deferred_and_recovery(tmp_path,monkeypatch):
    monkeypatch.setattr("bms.incidents.QUEUE_LIMIT",1)
    s=make_store(tmp_path)
    host=IncidentPolicy("host",failures=1,recoveries=1)
    app=IncidentPolicy("app",failures=1,recoveries=1)
    record(s,host,State.CRITICAL,100)
    record(s,app,State.CRITICAL,101)
    assert [r["state"] for r in rows(s,"notification_outbox")]==["PENDING","DEFERRED"]
    with s.connection() as db:
        db.execute("UPDATE notification_outbox SET state='SENT' WHERE incident_id=1")
    record(s,app,State.CRITICAL,102)
    record(s,host,State.OK,103)
    assert [r["state"] for r in rows(s,"notification_outbox")]==["SENT","PENDING","DEFERRED"]
    assert rows(s,"notification_outbox")[-1]["event"]=="RECOVERY"


def test_late_dependency_and_uncertainty_hold_unsent_open(tmp_path):
    s=make_store(tmp_path)
    parent=IncidentPolicy("host",failures=1,recoveries=1)
    child=IncidentPolicy("app",failures=1,recoveries=1,dependencies=("host",))
    record(s,child,State.CRITICAL,100)
    record(s,parent,State.CRITICAL,101)
    record(s,child,State.CRITICAL,102)
    assert rows(s,"notification_outbox")[0]["state"]=="HELD"
    record(s,parent,State.OK,103)
    record(s,child,State.CRITICAL,104)
    assert rows(s,"notification_outbox")[0]["state"]=="PENDING"
    record(s,child,State.UNKNOWN,105)
    assert rows(s,"notification_outbox")[0]["state"]=="HELD"
    record(s,child,State.OK,106)
    assert rows(s,"notification_outbox")[0]["state"]=="CANCELLED"
