"""What a question is doing right now, so the chat can show each step as it happens.

Keyed by the request id the browser chose for the question, and readable only by the person who asked it, because steps carry
SQL. Held in memory; finished questions are dropped after a while.
"""

import contextvars
import threading
import time
from contextlib import contextmanager

from backend import security

MAX_AGE_SECONDS = 600
MAX_ENTRIES = 200

_lock = threading.Lock()
_live: dict[str, dict] = {}
_current: contextvars.ContextVar[str] = contextvars.ContextVar("live", default="")


@contextmanager
def watch(request_id: str):
    """Record the progress of the work inside under `request_id`."""
    request_id = str(request_id or "")[:80]
    if not request_id:
        yield
        return
    now = time.time()
    with _lock:
        _drop_old(now)
        _live[request_id] = {"owner": security.current_user(), "phase": "starting", "detail": "", "sql": "", "since": now, "started": now,
                             "steps": [], "done": False, "touched": now}
    token = _current.set(request_id)
    try:
        yield
    finally:
        _current.reset(token)
        with _lock:
            entry = _live.get(request_id)
            if entry:
                entry.update(done=True, phase="done", detail="", sql="", touched=time.time())


def phase(name: str, detail: str = "", sql: str = "") -> None:
    """Say what the question is doing now, such as asking the model or running a query."""
    entry = _entry()
    if entry is not None:
        now = time.time()
        with _lock:
            entry.update(phase=name, detail=detail, sql=sql, since=now, touched=now)


def step(item: dict) -> None:
    """Add a finished step: a table looked at, a query run, the final query, the explanation."""
    entry = _entry()
    if entry is not None:
        with _lock:
            entry["steps"].append({**item, "at_ms": int((time.time() - entry["started"]) * 1000)})
            entry["touched"] = time.time()


def get(request_id: str) -> dict | None:
    with _lock:
        entry = _live.get(str(request_id or "")[:80])
        if entry is None or entry["owner"] != security.current_user():
            return None
        now = time.time()
        return {"phase": entry["phase"], "detail": entry["detail"], "sql": entry["sql"], "done": entry["done"], "steps": list(entry["steps"]),
                "phase_ms": int((now - entry["since"]) * 1000), "elapsed_ms": int((now - entry["started"]) * 1000)}


def _entry() -> dict | None:
    request_id = _current.get()
    return _live.get(request_id) if request_id else None


def _drop_old(now: float) -> None:
    for key in [key for key, entry in _live.items() if entry["touched"] < now - MAX_AGE_SECONDS]:
        del _live[key]
    while len(_live) >= MAX_ENTRIES:
        del _live[min(_live, key=lambda key: _live[key]["touched"])]
