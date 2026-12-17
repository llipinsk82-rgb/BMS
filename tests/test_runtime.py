import asyncio
import pytest
from bms.config import load_settings
from bms.runtime import build_scheduler, read_secret
from bms.storage import Store


def test_secret_file_validation(tmp_path):
    path=tmp_path/'token';path.write_text('example-token\n');path.chmod(0o600)
    assert read_secret(path)=='example-token'
    path.chmod(0o644)
    with pytest.raises(ValueError): read_secret(path)
    path.chmod(0o600);link=tmp_path/'link';link.symlink_to(path)
    with pytest.raises(OSError): read_secret(link)
    path.write_text('a\nb');
    with pytest.raises(ValueError): read_secret(path)


def test_runtime_missing_token_is_unknown(tmp_path):
    p=tmp_path/'bms.toml';p.write_text('''database="db.sqlite"
[proxmox]
source_id="pve"
origin="https://pve.invalid:8006"
token_id="monitor@pve!bms"
token_file="missing-token"
''')
    settings=load_settings(p)
    store=Store(settings.database)
    scheduler=build_scheduler(settings,store)
    spec,probe=scheduler.checks['pve/discovery']
    asyncio.run(scheduler._execute(spec,probe))
    assert store.current(spec.check_id)['reason']=='source_credentials_unavailable'
    assert not store.inventory('pve')
    p.write_text(p.read_text()+'token_secret="unsafe"\n')
    with pytest.raises(ValueError): load_settings(p)
