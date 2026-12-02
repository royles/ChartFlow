"""Paths and environment for a Cloudera AI project."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def data_dir() -> Path:
    """Directory for the SQLite catalog, saved settings and the sample warehouse."""
    raw = os.environ.get("CHARTFLOW_DATA_DIR", "data").strip() or "data"
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT / path
    path.mkdir(parents=True, exist_ok=True)
    return path


def max_rows() -> int:
    from backend import advanced

    return advanced.get("max_rows")


def query_timeout() -> int:
    from backend import advanced

    return advanced.get("query_timeout")


def audit_retention_days() -> int:
    from backend import advanced

    return advanced.get("audit_retention_days")
