"""Saved chats. A chat belongs to one data source and one user, and is made of the answers given in it."""

import uuid
from datetime import datetime, timezone

from backend import db, security
from backend.errors import BadRequest, NotFound


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def start(source_id: str, first_question: str) -> str:
    chat_id = str(uuid.uuid4())
    title = " ".join(first_question.split())[:80] or "New chat"
    stamp = _now()
    db.insert("conversations", {
        "id": chat_id, "source_id": source_id, "title": title, "created_at": stamp, "updated_at": stamp,
        "username": security.current_user(),
    })
    return chat_id


def _visible(chat_id: str, columns: str = "*") -> dict:
    row = db.one(f"SELECT {columns}, username FROM conversations WHERE id = ?", (chat_id,))
    if row is None or not security.can_see(row.get("username")):
        raise NotFound("That chat no longer exists.")
    return row


def check(source_id: str, chat_id: str) -> None:
    if _visible(chat_id, "source_id")["source_id"] != source_id:
        raise BadRequest("That chat belongs to another data source.")


def touch(chat_id: str) -> None:
    db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (_now(), chat_id))


def list_for_source(source_id: str) -> list[dict]:
    """The caller's own chats on a data source."""
    return db.many(
        "SELECT c.id, c.title, c.created_at, c.updated_at, "
        "(SELECT COUNT(*) FROM interactions i WHERE i.conversation_id = c.id) AS turns "
        "FROM conversations c WHERE c.source_id = ? AND c.username = ? ORDER BY c.updated_at DESC LIMIT 100",
        (source_id, security.current_user()),
    )


def get(chat_id: str) -> dict:
    row = _visible(chat_id)
    from backend import audit

    turns = [audit.public_item(item) for item in db.many(
        "SELECT * FROM interactions WHERE conversation_id = ? ORDER BY created_at, rowid", (chat_id,)
    )]
    from backend import uploads

    return {**row, "turns": turns, "uploads": uploads.for_chat(chat_id)}


def recent_context(chat_id: str, limit: int = 3) -> list[dict]:
    """The latest questions and the SQL that answered them, for follow-up questions."""
    if not chat_id:
        return []
    rows = db.many(
        "SELECT question, sql, chart_type, narrative FROM interactions WHERE conversation_id = ? AND sql IS NOT NULL "
        "ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (chat_id, limit),
    )
    return list(reversed(rows))


def delete(chat_id: str) -> None:
    _visible(chat_id, "id")
    from backend import uploads

    uploads.remove_chat(chat_id)
    db.execute("UPDATE interactions SET conversation_id = NULL WHERE conversation_id = ?", (chat_id,))
    if not db.execute("DELETE FROM conversations WHERE id = ?", (chat_id,)):
        raise NotFound("That chat no longer exists.")
