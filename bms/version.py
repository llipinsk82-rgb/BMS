"""Running version, kept in step with pyproject.toml by tests/test_version.py."""
from pathlib import Path
import re

__version__ = "0.8.1"


def release():
    """Release label from the deploy-written REVISION file next to the package, or None.

    One short line of [A-Za-z0-9._ -]; anything else (missing, odd, oversized) is None, never a guess.
    """
    try:
        with open(Path(__file__).resolve().parents[1] / "REVISION", "rb") as handle:
            line = handle.read(200).decode("ascii").splitlines()[0].strip()
    except (OSError, UnicodeError, IndexError):
        return None
    return line if re.fullmatch(r"[A-Za-z0-9._ -]{1,100}", line) else None
