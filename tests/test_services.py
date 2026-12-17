import asyncio
from dataclasses import replace
import httpx
import pytest
from bms.config import load_settings, Settings
from bms.models import State
from bms.services import ServiceSettings, probe_service
from bms.automation import JobEvidence, evaluate_job
from bms.runtime import build_scheduler
from bms.storage import Store


def test_http_checks_contract_and_never_redirects():
    config = ServiceSettings("web", "app", "http", "fixture.invalid",
                             url="https://fixture.invalid/health", expected_text="healthy")
    async def run():
        for status, body, state, reason in [
            (200,b"healthy",State.OK,"http_contract_met"),
            (200,b"proxy error",State.CRITICAL,"http_content_mismatch"),
            (503,b"healthy",State.CRITICAL,"http_status_mismatch"),
            (302,b"",State.CRITICAL,"http_status_mismatch"),
            (200,b"x"*262145,State.UNKNOWN,"http_response_too_large"),
        ]:
            calls = []
            def handler(req):
                calls.append(req)
                return httpx.Response(status,content=body,headers={"location":"https://else.invalid/"})
            obs = await probe_service(config, transport=httpx.MockTransport(handler))
            assert (obs.state,obs.reason)==(state,reason)
            assert len(calls)==1 and calls[0].method=="GET"
    asyncio.run(run())


@pytest.mark.parametrize("url",["https://other.invalid/","https://u:p@fixture.invalid/",
                                "https://fixture.invalid/?token=dummy","file:///etc/passwd"])
def test_http_url_guard(url):
    with pytest.raises(ValueError):
        ServiceSettings("web","app","http","fixture.invalid",url=url,expected_text="ok")


def test_real_loopback_tcp_and_dns():
    async def run():
        async def handler(reader, writer):
            writer.close()
            await writer.wait_closed()
        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        config = ServiceSettings("tcp","app","tcp","127.0.0.1",port=port)
        async with server:
            assert (await probe_service(config)).state == State.OK
        assert (await probe_service(config)).state == State.CRITICAL
        dns = ServiceSettings("dns","app","dns","127.0.0.1",expected_addresses=("127.0.0.1",))
        assert (await probe_service(dns)).state == State.OK
        assert (await probe_service(replace(dns,expected_addresses=("192.0.2.1",)))).reason == "dns_address_mismatch"
    asyncio.run(run())


def test_configuration_registers_independent_service(tmp_path):
    p = tmp_path/"config.toml"
    p.write_text('database="state.sqlite"\n[[services]]\ncheck_id="web"\nobject_id="app"\nkind="http"\nhost="fixture.invalid"\nurl="https://fixture.invalid/health"\nexpected_text="ok"\n')
    settings = load_settings(p)
    store = Store(settings.database)
    scheduler = build_scheduler(settings,store)
    assert set(scheduler.checks)=={"web"}
    assert store.current("web")["state"]=="UNKNOWN"


def test_job_outcomes_and_heartbeat_not_completion():
    def evaluate(e):
        return evaluate_job(e, due_at=100, grace=10, stale_after=30, now=120)
    base = JobEvidence(True,119,105,0,119)
    assert evaluate(base).state==State.OK
    assert evaluate(replace(base,last_exit_code=1)).reason=="automation_failed"
    assert evaluate(replace(base,last_completed_at=90)).reason=="automation_missed"
    assert evaluate(replace(base,enabled=False)).state==State.EXPECTED_OFFLINE
    assert evaluate(replace(base,observed_at=80)).state==State.STALE
    assert evaluate(replace(base,last_completed_at=None,last_exit_code=None)).reason=="automation_missed"
    assert evaluate(replace(base,last_completed_at=125)).state==State.UNKNOWN
