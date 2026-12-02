"""Saved chats. A chat belongs to one data source and is made of the answers given in it."""

import uuid
from datetime import datetime, timezone

from backend import db
from backend.errors import BadRequest, NotFound


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def start(source_id: str, first_question: str) -> str:
    chat_id = str(uuid.uuid4())
    title = " ".join(first_question.split())[:80] or "New chat"
    stamp = _now()
    db.insert("conversations", {"id": chat_id, "source_id": source_id, "title": title, "created_at": stamp, "updated_at": stamp})
    return chat_id


def check(source_id: str, chat_id: str) -> None:
    row = db.one("SELECT source_id FROM conversations WHERE id = ?", (chat_id,))
    if row is None:
        raise NotFound("That chat no longer exists.")
    if row["source_id"] != source_id:
        raise BadRequest("That chat belongs to another data source.")


def touch(chat_id: str) -> None:
    db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (_now(), chat_id))


def list_for_source(source_id: str) -> list[dict]:
    return db.many(
        "SELECT c.id, c.title, c.created_at, c.updated_at, "
        "(SELECT COUNT(*) FROM interactions i WHERE i.conversation_id = c.id) AS turns "
        "FROM conversations c WHERE c.source_id = ? ORDER BY c.updated_at DESC LIMIT 100",
        (source_id,),
    )


def get(chat_id: str) -> dict:
    row = db.one("SELECT * FROM conversations WHERE id = ?", (chat_id,))
    if row is None:
        raise NotFound("That chat no longer exists.")
    from backend import audit

    turns = [audit.public_item(item) for item in db.many(
        "SELECT * FROM interactions WHERE conversation_id = ? ORDER BY created_at, rowid", (chat_id,)
    )]
    return {**row, "turns": turns}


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
    db.execute("UPDATE interactions SET conversation_id = NULL WHERE conversation_id = ?", (chat_id,))
    if not db.execute("DELETE FROM conversations WHERE id = ?", (chat_id,)):
        raise NotFound("That chat no longer exists.")
