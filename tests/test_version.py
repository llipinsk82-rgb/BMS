"""Package version must be declared in pyproject.toml and match the release being prepared."""
import re
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_package_version_is_0_8_1():
    version = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert version == "0.8.1"


def test_runtime_version_matches_pyproject_and_release_label_is_strict(tmp_path, monkeypatch):
    from bms import version
    declared = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert version.__version__ == declared
    fake = tmp_path / "bms"
    fake.mkdir()
    monkeypatch.setattr(version, "__file__", str(fake / "version.py"))
    assert version.release() is None  # no REVISION file: never guess
    (tmp_path / "REVISION").write_text("v0.8.1 e0b84270113f\nignored second line\n")
    assert version.release() == "v0.8.1 e0b84270113f"
    (tmp_path / "REVISION").write_text("<script>alert(1)</script>")
    assert version.release() is None
    (tmp_path / "REVISION").write_text("x" * 500)
    assert version.release() is None
