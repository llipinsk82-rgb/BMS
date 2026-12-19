import asyncio
from dataclasses import replace
from pathlib import Path
from bms.delivery import DeliveryResult, Outbox, TelegramSettings, WatchdogSettings, send_telegram, send_watchdog, delivery_once, watchdog_once
from bms.incidents import IncidentPolicy
from bms.models import CheckSpec, Observation, State, utc_now
from bms.storage import Store


def store_with_incident(tmp_path,now):
    store=Store(tmp_path/"db.sqlite")
    store.register(CheckSpec("app","app",30,5,120))
    p=IncidentPolicy("app",failures=1,recoveries=1)
    store.record("app",Observation(State.CRITICAL,"http_content_mismatch",observed_at=now),incident_policy=p)
    return store,p


def private_file(tmp_path,name,content):
    p=tmp_path/name
    p.write_text(content)
    p.chmod(0o600)
    return p


def test_delivery_retry_recovery_and_uncertainty(tmp_path):
    now=utc_now()
    store,p=store_with_incident(tmp_path,now)
    outbox=Outbox(store,{"app":p})
    cfg=TelegramSettings(private_file(tmp_path,"token","123:synthetic_value"),private_file(tmp_path,"chat","1234"))
    calls=[]
    def sender(token,chat,message,timeout):
        calls.append(message)
        return DeliveryResult("RETRY",30) if len(calls)==1 else DeliveryResult("SENT")
    assert asyncio.run(delivery_once(outbox,cfg,sender=sender,now=now+1))=="RETRY"
    assert asyncio.run(delivery_once(outbox,cfg,sender=sender,now=now+15))=="idle"
    assert asyncio.run(delivery_once(outbox,cfg,sender=sender,now=now+31))=="SENT"
    assert "KRYTYCZNY" in calls[0] and "123:synthetic_value" not in calls[0]
    store.record("app",Observation(State.OK,"healthy",observed_at=now+32),incident_policy=p)
    assert asyncio.run(delivery_once(outbox,cfg,sender=sender,now=now+33))=="SENT"
    assert calls[-1].startswith("🟢 PRZYWRÓCONO")
    assert outbox.channel_status()=={"SENT":2}


def test_outbox_interrupted_is_uncertain_and_no_duplicate(tmp_path):
    now=utc_now()
    store,p=store_with_incident(tmp_path,now)
    outbox=Outbox(store,{"app":p})
    assert outbox.claim(now+1)
    recovered=Outbox(Store(store.path),{"app":p})
    recovered.recover_interrupted()
    assert recovered.channel_status()=={"UNCERTAIN":1}
    assert recovered.claim(now+2) is None


def test_telegram_fixed_endpoint_and_result_contract():
    calls=[]
    def transport(host,path,body,timeout):
        calls.append((host,path,body))
        return 429,b'{"parameters":{"retry_after":42}}'
    assert send_telegram("123:synthetic_value","1234","hello",3,transport=transport)==DeliveryResult("RETRY",42)
    assert calls[0][0]=="api.telegram.org" and calls[0][1].endswith("/sendMessage")
    assert send_telegram("bad/path","1234","hello",3,transport=transport).status=="FAILED"
    assert len(calls)==1


def test_watchdog_requires_fresh_scheduler_and_observations(tmp_path):
    now=utc_now()
    store,p=store_with_incident(tmp_path,now)
    cfg=WatchdogSettings(private_file(tmp_path,"ping","00000000-0000-0000-0000-000000000001"))
    class Scheduler:
        checks={"app":None}
        def __init__(self): self.store=store; self.ready=True
        def healthy(self): return self.ready
    scheduler=Scheduler()
    calls=[]
    def sender(ping,timeout):
        calls.append(ping)
        return True
    assert asyncio.run(watchdog_once(scheduler,cfg,sender=sender))=="sent"
    scheduler.ready=False
    assert asyncio.run(watchdog_once(scheduler,cfg,sender=sender))=="scheduler_not_ready"
    assert len(calls)==1
    assert not send_watchdog("https://else.invalid",5,transport=lambda *args: (200,b"OK"))
