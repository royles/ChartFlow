"""The audit log: every answer, with the SQL, the chart and the ratings it received.

Feedback is append-only. Changing or withdrawing a vote adds an event, so the
history is kept and the latest event is the current rating.
"""

import uuid
from datetime import datetime, timedelta, timezone

from backend import db, security
from backend.errors import BadRequest, NotFound

RATINGS = ("up", "down", "none")
REASONS = ("", "wrong_data", "wrong_sql", "wrong_chart", "hard_to_read", "incomplete", "other")
STORED_ROWS = 2000  # rows kept with an answer so its chart can be redrawn later


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def record(item: dict) -> str:
    interaction_id = str(uuid.uuid4())
    rows = item.get("rows") or []
    db.insert(
        "interactions",
        {
            "id": interaction_id,
            "created_at": _now(),
            "source": item.get("source") if item.get("source") in ("ui", "mcp", "api") else "api",
            "source_id": item.get("source_id"),
            "source_name": item.get("source_name"),
            "dialect": item.get("dialect"),
            "conversation_id": item.get("conversation_id") or None,
            "question": item["question"],
            "mode": item["mode"],
            "sql": item.get("sql"),
            "narrative": item.get("narrative"),
            "chart_type": item.get("chart_type"),
            "chart": item.get("chart"),
            "result_columns": item.get("columns"),
            "result_rows": rows[:STORED_ROWS],
            "row_count": item.get("row_count"),
            "truncated": 1 if item.get("truncated") or len(rows) > STORED_ROWS else 0,
            "steps": item.get("steps"),
            "llm_provider": item.get("llm_provider") or "",
            "llm_model": item.get("llm_model") or "",
            "elapsed_ms": item.get("elapsed_ms"),
            "review": item.get("review"),
            "followups": None,
            "error": item.get("error"),
            "username": security.current_user(),
        },
    )
    return interaction_id


def get_row(interaction_id: str) -> dict:
    """An answer, if the caller may see it. Answers belong to the user who asked, because do-as results can differ per user."""
    row = db.one("SELECT * FROM interactions WHERE id = ?", (interaction_id,))
    if row is None or not security.can_see(row.get("username")):
        raise NotFound("That answer is not in the audit log.")
    return row


def _rating(interaction_id: str) -> dict:
    row = db.one("SELECT rating, reason, comment FROM feedback WHERE interaction_id = ? ORDER BY id DESC LIMIT 1", (interaction_id,))
    if row is None or row["rating"] == "none":
        return {"rating": None, "reason": "", "comment": ""}
    return row


def public_item(row: dict, include_rows: bool = True) -> dict:
    """An answer as the UI shows it, with its current rating."""
    out = {key: row.get(key) for key in (
        "id", "created_at", "source", "source_id", "source_name", "dialect", "conversation_id", "question", "mode", "sql",
        "narrative", "chart_type", "row_count", "elapsed_ms", "llm_provider", "llm_model", "error", "steps", "review", "username",
    )}
    out["interaction_id"] = row["id"]
    out["truncated"] = bool(row.get("truncated"))
    chart = row.get("chart") or {}
    out["chart"] = chart
    out["columns"] = row.get("result_columns") or []
    out["rows"] = (row.get("result_rows") or []) if include_rows else []
    out["feedback"] = _rating(row["id"])
    return out


def get(interaction_id: str) -> dict:
    return public_item(get_row(interaction_id))


def update_review(interaction_id: str, review: dict) -> None:
    db.update("interactions", interaction_id, {"review": review})


def update_chart(interaction_id: str, chart: dict, review: dict) -> None:
    """Replace an answer's chart, for when the reviewer found a better one."""
    db.update("interactions", interaction_id, {"chart": chart, "chart_type": chart.get("type"), "review": review})


def rate(interaction_id: str, rating: str, reason: str = "", comment: str = "") -> dict:
    rating = str(rating or "").strip().lower()
    if rating not in RATINGS:
        raise BadRequest("rating must be up, down or none.")
    reason = str(reason or "").strip().lower()
    if reason not in REASONS:
        raise BadRequest(f"reason must be one of: {', '.join(r for r in REASONS if r)}.")
    comment = str(comment or "").strip()
    if len(comment) > 1000:
        raise BadRequest("The comment must be 1000 characters or fewer.")
    get_row(interaction_id)
    if rating != "down":
        reason, comment = "", comment if rating == "up" else ""
    db.insert("feedback", {"interaction_id": interaction_id, "rating": rating, "reason": reason, "comment": comment, "created_at": _now()})
    return _rating(interaction_id) | {"interaction_id": interaction_id}


def list_items(source_id: str = "", rating: str = "", reviewed: str = "", limit: int = 50, offset: int = 0) -> dict:
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    where, params = [], []
    if source_id:
        where.append("i.source_id = ?")
        params.append(source_id)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    rows = db.many(f"SELECT i.* FROM interactions i{clause} ORDER BY i.created_at DESC, i.rowid DESC", tuple(params))
    items = [public_item(row, include_rows=False) for row in rows]
    if rating in ("up", "down"):
        items = [item for item in items if item["feedback"]["rating"] == rating]
    elif rating == "unrated":
        items = [item for item in items if item["feedback"]["rating"] is None]
    if reviewed == "low":
        items = [item for item in items if _low(item)]
    stats = _stats(items)
    return {"items": items[offset : offset + limit], "total": len(items), "stats": stats}


def _low(item: dict) -> bool:
    llm = ((item.get("review") or {}).get("llm") or {})
    scores = [llm.get(part, {}).get("score") for part in ("sql", "chart")]
    return any(isinstance(score, (int, float)) and score <= 2 for score in scores)


def _stats(items: list[dict]) -> dict:
    up = sum(1 for item in items if item["feedback"]["rating"] == "up")
    down = sum(1 for item in items if item["feedback"]["rating"] == "down")
    scores = {"sql": [], "chart": []}
    for item in items:
        llm = ((item.get("review") or {}).get("llm") or {})
        for part in scores:
            value = llm.get(part, {}).get("score")
            if isinstance(value, (int, float)):
                scores[part].append(value)
    avg = lambda values: round(sum(values) / len(values), 2) if values else None  # noqa: E731
    return {
        "answers": len(items), "up": up, "down": down,
        "approval": round(up / (up + down), 3) if up + down else None,
        "avg_sql_score": avg(scores["sql"]), "avg_chart_score": avg(scores["chart"]),
    }


def export(source_id: str = ""):
    where, params = ("WHERE source_id = ?", (source_id,)) if source_id else ("", ())
    for row in db.many(f"SELECT * FROM interactions {where} ORDER BY created_at, rowid", params):
        item = public_item(row, include_rows=False)
        item["feedback_events"] = db.many(
            "SELECT rating, reason, comment, created_at FROM feedback WHERE interaction_id = ? ORDER BY id", (row["id"],)
        )
        yield item


def purge(days: int) -> int:
    if days <= 0:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
    # Answers shown on a dashboard are kept, so the dashboard can still be drawn and refreshed.
    removed = db.execute(
        "DELETE FROM interactions WHERE created_at < ? AND id NOT IN (SELECT interaction_id FROM dashboard_tiles)", (cutoff,)
    )
    db.execute("DELETE FROM conversations WHERE id NOT IN (SELECT DISTINCT conversation_id FROM interactions WHERE conversation_id IS NOT NULL)")
    return removed
