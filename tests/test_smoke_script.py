"""scripts/bms-smoke.py understands the v0.3 markup (run against the app in-process)."""
import importlib.util
from pathlib import Path
from fastapi.testclient import TestClient
from bms.config import Settings
from bms.panel import PanelSettings
from bms.runtime import build_scheduler
from bms.storage import Store
from bms.web import create_app

SPEC = importlib.util.spec_from_file_location("bms_smoke", Path(__file__).parent.parent / "scripts" / "bms-smoke.py")
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


def run(tmp_path, monkeypatch, capsys, *flags):
    p = tmp_path / "password"
    p.write_text("synthetic-long-password")
    p.chmod(0o600)
    settings = Settings(tmp_path / "db.sqlite", panel=PanelSettings("operator", p))
    scheduler = build_scheduler(settings, Store(settings.database))
    scheduler.healthy = lambda: True  # in-process: no scheduler loop
    client = TestClient(create_app(scheduler), base_url="https://fixture.invalid")

    def get(self, path, auth=None):
        r = client.get(path, headers={"Authorization": auth} if auth else {})
        return r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content
    monkeypatch.setattr(smoke.Client, "get", get)
    code = smoke.main(["--url", "https://fixture.invalid", "--password-file", str(p), *flags])
    return code, capsys.readouterr().out


def test_smoke_passes_on_v03_panel_and_never_prints_password(tmp_path, monkeypatch, capsys):
    code, out = run(tmp_path, monkeypatch, capsys, "--panel")
    assert "synthetic-long-password" not in out
    assert "PASS dashboard ring" in out and "PASS live marker — NA ŻYWO" in out and "PASS KPI rows" in out
    assert "PASS font inter-400.woff2" in out and "PASS no-auth / -> 401" in out
    assert "PASS 24 h strips labelled — 0 of 0 configured sources" in out
    assert "RESULT PASS" in out and code == 0


def test_smoke_channels_report_unconfigured_as_failure(tmp_path, monkeypatch, capsys):
    code, out = run(tmp_path, monkeypatch, capsys, "--channels")
    assert "FAIL channel Telegram — Nie skonfigurowano" in out and code == 1
