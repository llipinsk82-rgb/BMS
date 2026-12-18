import os
import shutil
import sqlite3

import pytest

from bms.models import CheckSpec, Observation, State
from bms.storage import Store, verify_database


def test_online_backup_integrity_and_isolated_restore(tmp_path):
    source = Store(tmp_path / "live.sqlite3")
    source.register(CheckSpec("fixture", "machine/731", 30, 5, 90))
    source.record("fixture", Observation(State.OK, "healthy", {"value": 42}, 100))
    backup = source.backup(tmp_path / "backup.sqlite3")
    assert backup.stat().st_mode & 0o777 == 0o600
    assert verify_database(backup) == {
        "schema_version": 7, "checks": 1, "samples": 1, "incidents": 0
    }
    restored = tmp_path / "restored.sqlite3"
    shutil.copyfile(backup, restored)
    os.chmod(restored, 0o600)
    reopened = Store(restored)
    assert reopened.current("fixture", now=100)["metrics"] == {"value": 42}
    with reopened.connection() as database:
        assert database.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_backup_refuses_overwrite_symlink_and_public_file(tmp_path):
    source = Store(tmp_path / "live.sqlite3")
    target = tmp_path / "backup.sqlite3"
    target.write_bytes(b"existing")
    with pytest.raises(ValueError):
        source.backup(target)
    target.unlink()
    target.symlink_to(source.path)
    with pytest.raises(ValueError):
        source.backup(target)
    with pytest.raises(ValueError):
        source.backup(source.path)
    target.unlink()
    target.symlink_to(tmp_path / "missing.sqlite3")
    with pytest.raises(ValueError):
        source.backup(target)
    target.unlink()
    source.backup(target)
    os.chmod(target, 0o644)
    with pytest.raises(ValueError):
        verify_database(target)


def test_backup_closes_every_connection_before_publishing(tmp_path, monkeypatch):
    source = Store(tmp_path / "live.sqlite3")
    opened = []
    real_connect = sqlite3.connect
    real_replace = os.replace

    def tracking_connect(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        opened.append(connection)
        return connection

    def checked_replace(*args, **kwargs):
        for connection in opened:
            with pytest.raises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
        return real_replace(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", tracking_connect)
    monkeypatch.setattr(os, "replace", checked_replace)
    source.backup(tmp_path / "backup.sqlite3")
    assert len(opened) == 2


def test_verify_detects_corrupt_or_wrong_schema(tmp_path):
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not sqlite")
    os.chmod(corrupt, 0o600)
    with pytest.raises(sqlite3.DatabaseError):
        verify_database(corrupt)
    wrong = tmp_path / "wrong.sqlite3"
    with sqlite3.connect(wrong) as database:
        database.execute("PRAGMA user_version=99")
    os.chmod(wrong, 0o600)
    with pytest.raises(sqlite3.DatabaseError):
        verify_database(wrong)
