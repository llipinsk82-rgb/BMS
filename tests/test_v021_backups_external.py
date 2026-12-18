"""v0.2.1: plans judged from task history without archive listing; declared external daily vzdump."""
from datetime import datetime, timezone
import pytest
from bms.automation import ExternalVzdump, external_vzdump_state
from bms.config import load_settings
from bms.models import State
from test_vzdump_automation import AUDITOR, DUE, SCHEDULED, UP1, UP2, poll, task

NIGHT = ExternalVzdump("nightly-fixture", "04:30", "07:00")
DAY = datetime(2026, 12, 17, tzinfo=timezone.utc).timestamp()


def row(start, status="OK", end=None, upid="UPID:x"):
    return dict(type="vzdump", id="731", upid=upid, starttime=start,
                endtime=end if end is not None else (None if status == "RUNNING" else start + 600), status=status)


@pytest.mark.parametrize("now,tasks,covers,expected", [
    # after today's window: judged on today's runs
    (DAY + 8 * 3600, [row(DAY + 5 * 3600 + 600)], True, (State.OK, "automation_completed")),
    (DAY + 8 * 3600, [row(DAY + 5 * 3600, "job errors")], True, (State.CRITICAL, "automation_failed")),
    (DAY + 8 * 3600, [row(DAY + 5 * 3600, "RUNNING")], True, (State.CRITICAL, "automation_overdue")),
    (DAY + 8 * 3600, [row(DAY + 5 * 3600, "WARNINGS: 1")], True, (State.UNKNOWN, "automation_outcome_unknown")),
    (DAY + 8 * 3600, [row(DAY + 3 * 3600)], True, (State.CRITICAL, "automation_missed")),  # outside window
    (DAY + 8 * 3600, [], False, (State.UNKNOWN, "automation_history_incomplete")),
    # inside today's window: running is fine; before any run the previous window is judged
    (DAY + 5 * 3600, [row(DAY + 4.9 * 3600, "RUNNING")], True, (State.UNKNOWN, "automation_running")),
    (DAY + 5 * 3600, [row(DAY - 86400 + 5 * 3600)], True, (State.OK, "automation_completed")),
    (DAY + 3 * 3600, [row(DAY - 86400 + 5 * 3600)], True, (State.OK, "automation_completed")),
    (DAY + 3 * 3600, [], True, (State.CRITICAL, "automation_missed")),
])
def test_external_window_states(now, tasks, covers, expected):
    obs, start, runs = external_vzdump_state(NIGHT, tasks, now=now, history_covers=lambda due: covers)
    assert (obs.state, obs.reason) == expected


@pytest.mark.parametrize("args", [("j", "04:30", "07:00", None, "bad storage"), ("j", "07:00", "04:30"), ("j", "4:30", "07:00"), ("j", "04:30", "24:00"),
                                  ("vzdump-unplanned", "04:30", "07:00"), ("bad id", "04:30", "07:00")])
def test_external_job_validation(args):
    with pytest.raises(ValueError):
        ExternalVzdump(*args)


EXTERNAL = "INFO: starting new backup job: vzdump 733 --mode snapshot --storage fixture-local --compress zstd"


def upid(n, vmid):
    return f"UPID:fixture-node:0000B{n:03d}:0123ABCF:6761F3A1:vzdump:{vmid}:root@pam:"


def test_poll_claims_only_matching_window_runs_for_external_job(tmp_path):
    day = DUE - DUE % 86400
    now = day + 11 * 3600
    inside = task(upid(1, 733), vmid="733", start=day + 5 * 3600, end=day + 5 * 3600 + 300)
    # a Proxmox-scheduled run (has --node) inside the window is not the external job
    plan_like = task(upid(2, 735), vmid="735", start=day + 5 * 3600 + 60, end=day + 5 * 3600 + 120)
    manual = task(upid(3, 734), vmid="734", start=day + 10 * 3600, end=day + 10 * 3600 + 60)
    # yesterday's run of the 03:45 plan: plan history, not unplanned work
    history = task(upid(4, 731), vmid="731", start=DUE - 86400 + 4, end=DUE - 86400 + 200)
    logs = {UP1: SCHEDULED, upid(1, 733): EXTERNAL, upid(2, 735): SCHEDULED.replace("731", "735")}
    ext = ExternalVzdump("nightly-fixture", "04:30", "07:00", "fixture-node", "fixture-local")
    _, store, _ = poll(tmp_path, [manual, plan_like, inside, task(UP1), history], logs, now=now, external=(ext,))
    rows = {r["plan_id"]: r for r in store.backups("fixture/backups", now=now)}
    job = rows["nightly-fixture"]
    assert job["external"] and job["automation_only"] and job["automation_state"] == State.OK
    assert job["runs_seen"] == 1 and job["schedule"] == "codziennie 04:30–07:00 UTC"
    unplanned = rows["vzdump-unplanned"]
    assert unplanned["informational"] and unplanned["runs_seen"] == 2  # manual + the --node run in the window


def test_external_job_missed_when_only_plan_runs_are_in_the_window(tmp_path):
    day = DUE - DUE % 86400
    now = day + 11 * 3600
    plan_like = task(upid(2, 735), vmid="735", start=day + 5 * 3600, end=day + 5 * 3600 + 120)
    ext = ExternalVzdump("nightly-fixture", "04:30", "07:00", "fixture-node")
    _, store, _ = poll(tmp_path, [plan_like, task(UP1)], {UP1: SCHEDULED, upid(2, 735): SCHEDULED.replace("731", "735")},
                       now=now, external=(ext,))
    job = {r["plan_id"]: r for r in store.backups("fixture/backups", now=now)}["nightly-fixture"]
    assert (job["automation_state"], job["automation_reason"]) == (State.CRITICAL, "automation_missed")


def test_without_archive_listing_a_missed_run_is_critical_and_a_pending_one_unknown(tmp_path):
    _, store, _ = poll(tmp_path, [], {}, now=DUE + 7200, permissions=AUDITOR)
    job = {r["plan_id"]: r for r in store.backups("fixture/backups", now=DUE + 7200)}["fixture-job"]
    assert (job["state"], job["reason"], job["archive"]) == (State.CRITICAL, "backup_missed", "NOT_VERIFIED")
    (tmp_path / "p").mkdir()
    _, store, _ = poll(tmp_path / "p", [], {}, now=DUE + 60, permissions=AUDITOR)
    job = {r["plan_id"]: r for r in store.backups("fixture/backups", now=DUE + 60)}["fixture-job"]
    assert (job["state"], job["reason"]) == (State.UNKNOWN, "backup_due_pending")
    (tmp_path / "f").mkdir()
    _, store, _ = poll(tmp_path / "f", [task(UP1, status="job errors")], {UP1: SCHEDULED}, now=DUE + 7200, permissions=AUDITOR)
    job = {r["plan_id"]: r for r in store.backups("fixture/backups", now=DUE + 7200)}["fixture-job"]
    assert (job["state"], job["reason"]) == (State.CRITICAL, "backup_job_failed")


def test_config_loads_external_jobs_and_known_gaps(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('''database = "db.sqlite"
[proxmox]
source_id = "fixture"
origin = "https://fixture.invalid"
token_id = "fixture@pve!monitor"
token_file = "token"
backup_enabled = true
backup_timezone = "UTC"
[[proxmox.external_vzdump]]
job_id = "nightly-fixture"
window_start = "04:30"
window_end = "07:00"
[[known_gaps]]
name = "Fixture health"
reason = "Not reachable from BMS."
close = "Open the firewall."
''')
    settings = load_settings(cfg)
    assert settings.proxmox.external_vzdump[0].job_id == "nightly-fixture"
    assert settings.known_gaps[0].close == "Open the firewall."
    cfg.write_text(cfg.read_text().replace('close = "Open the firewall."', 'close = ""'))
    with pytest.raises(ValueError):
        load_settings(cfg)
