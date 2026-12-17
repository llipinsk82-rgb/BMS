from datetime import datetime, timezone
import pytest
from bms.backup_schedule import previous_due
from bms.adapters.backup_inventory import targets_from_jobs, latest_archive, matched_job_history, target_due


def ts(day,hour,minute):return datetime(2026,12,day,hour,minute,tzinfo=timezone.utc).timestamp()


def test_observed_schedules():
    now=ts(17,15,30)
    assert previous_due('04:20',now,'Etc/UTC')==ts(17,4,20)
    assert previous_due('fri 02:10',now,'UTC')==ts(11,2,10)
    assert previous_due('thu 02:10',now,'UTC')==ts(17,2,10)
    assert previous_due('mon 02:10',now,'UTC')==ts(14,2,10)
    assert previous_due('17:00',now,'UTC')==ts(16,17,0)
    assert previous_due('mon..fri 02:10',now,'UTC') is None
    assert previous_due('04:20',now,'Europe/London') is None


def test_scoped_archives_and_ambiguous_tasks():
    base=dict(node='fixture-node',storage='local',vmid='731',schedule='05:25',enabled=1)
    local=dict(base,id='local731');offsite=dict(base,id='offsite731',storage='fixture-remote',schedule='thu 02:10')
    targets,unknown=targets_from_jobs([local,offsite,dict(base,id='dynamic',all=1)])
    assert len(targets)==2 and unknown==['dynamic']
    now=ts(17,15,30)
    records=[dict(vmid=731,volid='local:backup/a.tar.zst',ctime=ts(17,5,25)),dict(vmid=731,volid='fixture-remote:backup/b.tar.zst',ctime=ts(17,2,10))]
    assert latest_archive(targets[0],records,now=now)==ts(17,5,25)
    assert latest_archive(targets[1],records,now=now)==ts(17,2,10)
    assert target_due(targets[0],now,'Etc/UTC')==ts(17,5,25)
    task=dict(type='vzdump',id='731',node='fixture-node',status='OK')
    assert not matched_job_history(targets[0],[task])
    scoped=dict(task,job_id='local731',storage='local')
    assert matched_job_history(targets[0],[scoped])==[scoped]
    assert not matched_job_history(targets[1],[scoped])
    with pytest.raises(ValueError):targets_from_jobs([local,local])
