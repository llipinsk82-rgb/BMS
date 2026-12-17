import sqlite3
import pytest
from bms.inventory import InventoryObject, machine_state
from bms.models import CheckSpec, Observation, State
from bms.storage import Store


def test_migration_preserves_v1_state(tmp_path):
    # Construct the schema produced by the original released sandbox commit.
    p=tmp_path/'existing.db'
    with sqlite3.connect(p) as db:
        db.executescript('''CREATE TABLE checks (check_id TEXT PRIMARY KEY, object_id TEXT NOT NULL,
                    interval REAL NOT NULL, timeout REAL NOT NULL, stale_after REAL NOT NULL);
                CREATE TABLE current_state (check_id TEXT PRIMARY KEY REFERENCES checks(check_id),
                    state TEXT NOT NULL, reason TEXT NOT NULL, observed_at REAL NOT NULL, metrics TEXT NOT NULL);
                CREATE TABLE samples (id INTEGER PRIMARY KEY, check_id TEXT NOT NULL REFERENCES checks(check_id),
                    state TEXT NOT NULL, reason TEXT NOT NULL, observed_at REAL NOT NULL, metrics TEXT NOT NULL);
                CREATE INDEX samples_check_time ON samples(check_id, observed_at DESC, id DESC);
                CREATE INDEX samples_time ON samples(observed_at);
                CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO checks VALUES ('a','machine/100',30,5,90);
                INSERT INTO current_state VALUES ('a','OK','healthy',100,'{}');
                PRAGMA user_version=1;''')
    s=Store(p)
    assert s.current('a',101)['state']=='OK'
    with s.connection() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0]==4
        assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    assert Store(p).inventory('pve')==[]


def test_inventory_rename_discovery_and_source_loss(tmp_path):
    s=Store(tmp_path/'data.db')
    a=InventoryObject('pve/vm/100','vm','old')
    b=InventoryObject('pve/vm/101','vm','new')
    assert s.apply_inventory('pve',[a],100)
    assert s.inventory('pve')[0]['expected_state']=='pending'
    s.set_expected_state(a.object_id,'running')
    s.apply_inventory('pve',[InventoryObject(a.object_id,'vm','renamed'),b],110)
    rows=s.inventory('pve')
    assert len(rows)==2 and rows[0]['name']=='renamed' and rows[0]['expected_state']=='running'
    s.mark_source_unavailable('pve',120)
    rows=s.inventory('pve')
    assert all(not x['source_available'] and x['available'] for x in rows)
    assert rows[0]['source_last_success']==110
    assert not s.apply_inventory('pve',[a],115)
    s.apply_inventory('pve',[b],130)
    rows=Store(s.path).inventory('pve')
    assert rows[0]['available']==0 and rows[0]['source_available']==1
    assert rows[0]['expected_state']=='running' and rows[0]['observed_at']==110


def test_inventory_atomic_rejection(tmp_path):
    s=Store(tmp_path/'data.db'); a=InventoryObject('pve/vm/100','vm','name')
    s.apply_inventory('pve',[a],100)
    with pytest.raises(ValueError): s.apply_inventory('pve',[a,a],110)
    with pytest.raises(ValueError): s.apply_inventory('other',[a],120)
    with pytest.raises(ValueError): s.apply_inventory('pve',[InventoryObject(a.object_id,'lxc','name')],130)
    assert s.inventory('pve')[0]['observed_at']==100
    with pytest.raises(ValueError): s.set_expected_state(a.object_id,'invalid')
    with pytest.raises(KeyError): s.set_expected_state('missing','running')


@pytest.mark.parametrize('actual,expected,available,state',[
    ('stopped','pending',True,State.UNKNOWN),('stopped','any',True,State.EXPECTED_OFFLINE),
    ('stopped','stopped',True,State.EXPECTED_OFFLINE),('stopped','running',True,State.CRITICAL),
    ('running','stopped',True,State.CRITICAL),('running','running',True,State.OK),
    ('running','any',True,State.OK),('running','running',False,State.UNKNOWN),
    ('unknown','running',True,State.UNKNOWN)])
def test_expected_state(actual,expected,available,state):
    assert machine_state(actual,expected,available)[0]==state


def test_reappearing_identity_requires_policy_review(tmp_path):
    s=Store(tmp_path/'data.db'); a=InventoryObject('pve/qemu/102','qemu','old')
    s.apply_inventory('pve',[a],100);s.set_expected_state(a.object_id,'stopped')
    s.mark_source_unavailable('pve',110)
    s.apply_inventory('pve',[a],120)
    assert s.inventory('pve')[0]['expected_state']=='stopped'
    s.apply_inventory('pve',[],130)
    s.apply_inventory('pve',[InventoryObject(a.object_id,'qemu','replacement')],140)
    assert s.inventory('pve')[0]['expected_state']=='pending'
