"""SQLite catalog: data sources, their tables, saved chats, dashboards, and the audit log.

The warehouses hold the data. This database only remembers how to reach them,
which tables the app may use, and what was asked and answered.
"""

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from backend import security
from backend.settings import data_dir

_init_lock = threading.Lock()
_ready: set[str] = set()

_JSON_COLUMNS = {
    "config",
    "columns",
    "sample",
    "result_columns",
    "result_rows",
    "chart",
    "steps",
    "review",
    "followups",
    "starters",
    "data",
    "hint",
    "schema_model",
}


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    database = data_dir() / "chartflow.db"
    key = str(database)
    needs_init = key not in _ready or not database.exists()
    conn = sqlite3.connect(database, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if needs_init:
        with _init_lock:
            if key not in _ready or conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'data_sources'").fetchone() is None:
                _init(conn)
                conn.commit()
                _ready.add(key)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _init(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS data_sources (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL,
            dialect TEXT NOT NULL,
            config TEXT NOT NULL DEFAULT '{}',
            refreshed_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS catalog_tables (
            id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL REFERENCES data_sources(id) ON DELETE CASCADE,
            schema_name TEXT NOT NULL DEFAULT '',
            table_name TEXT NOT NULL,
            included INTEGER NOT NULL DEFAULT 1,
            description TEXT NOT NULL DEFAULT '',
            columns TEXT NOT NULL DEFAULT '[]',
            sample TEXT NOT NULL DEFAULT '[]',
            UNIQUE (source_id, schema_name, table_name)
        );
        CREATE INDEX IF NOT EXISTS catalog_tables_source ON catalog_tables(source_id);
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS conversations_source ON conversations(source_id, updated_at);
        CREATE TABLE IF NOT EXISTS uploads (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL DEFAULT '',
            conversation_id TEXT,
            table_name TEXT NOT NULL,
            label TEXT NOT NULL,
            columns TEXT NOT NULL,
            data TEXT NOT NULL,
            row_count INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            used_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS uploads_chat ON uploads(conversation_id);
        CREATE INDEX IF NOT EXISTS uploads_user ON uploads(username, used_at);
        CREATE TABLE IF NOT EXISTS interactions (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            source TEXT NOT NULL,
            source_id TEXT,
            source_name TEXT,
            dialect TEXT,
            conversation_id TEXT,
            question TEXT NOT NULL,
            mode TEXT NOT NULL,
            sql TEXT,
            narrative TEXT,
            chart_type TEXT,
            chart TEXT,
            result_columns TEXT,
            result_rows TEXT,
            row_count INTEGER,
            truncated INTEGER,
            steps TEXT,
            llm_provider TEXT,
            llm_model TEXT,
            elapsed_ms INTEGER,
            review TEXT,
            followups TEXT,
            error TEXT
        );
        CREATE INDEX IF NOT EXISTS interactions_created ON interactions(created_at);
        CREATE INDEX IF NOT EXISTS interactions_source ON interactions(source_id);
        CREATE INDEX IF NOT EXISTS interactions_conversation ON interactions(conversation_id);
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            interaction_id TEXT NOT NULL REFERENCES interactions(id) ON DELETE CASCADE,
            rating TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            comment TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS feedback_interaction ON feedback(interaction_id);
        CREATE TABLE IF NOT EXISTS dashboards (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            refreshed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS dashboards_user ON dashboards(username, updated_at);
        CREATE TABLE IF NOT EXISTS dashboard_tiles (
            id TEXT PRIMARY KEY,
            dashboard_id TEXT NOT NULL REFERENCES dashboards(id) ON DELETE CASCADE,
            interaction_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            width INTEGER NOT NULL DEFAULT 6,
            height TEXT NOT NULL DEFAULT 'medium',
            hint TEXT NOT NULL DEFAULT '{}',
            chart TEXT,
            error TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS dashboard_tiles_board ON dashboard_tiles(dashboard_id, position);
        """
    )
    # Who asked: the signed-in user, or '' from before sign-in or with it turned off.
    for table in ("interactions", "conversations"):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "username" not in columns:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN username TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise
    # Data sources from before ownership belong to the first admin and stay shared.
    for definition in ("owner TEXT NOT NULL DEFAULT ''", "visibility TEXT NOT NULL DEFAULT 'private'", "starters TEXT", "schema_model TEXT"):
        try:
            conn.execute(f"ALTER TABLE data_sources ADD COLUMN {definition}")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise
    conn.execute("UPDATE data_sources SET owner = ?, visibility = 'public' WHERE owner = ''", (security.admin_name(),))
    conn.execute("CREATE INDEX IF NOT EXISTS data_sources_owner ON data_sources(owner)")


def _row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    data: dict[str, Any] = dict(row)
    for key in _JSON_COLUMNS & data.keys():
        raw = data[key]
        if isinstance(raw, str):
            try:
                data[key] = json.loads(raw)
            except ValueError:
                data[key] = None
    return data


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def execute(sql: str, params: tuple = ()) -> int:
    with connection() as conn:
        return conn.execute(sql, params).rowcount


def one(sql: str, params: tuple = ()) -> dict | None:
    with connection() as conn:
        return _row(conn.execute(sql, params).fetchone())


def many(sql: str, params: tuple = ()) -> list[dict]:
    with connection() as conn:
        return [_row(row) for row in conn.execute(sql, params).fetchall()]


def insert(table: str, values: dict) -> None:
    keys = list(values)
    marks = ", ".join("?" for _ in keys)
    cells = tuple(dumps(values[key]) if key in _JSON_COLUMNS and values[key] is not None else values[key] for key in keys)
    with connection() as conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(keys)}) VALUES ({marks})", cells)


def update(table: str, row_id: str, values: dict) -> None:
    if not values:
        return
    keys = list(values)
    cells = [dumps(values[key]) if key in _JSON_COLUMNS and values[key] is not None else values[key] for key in keys]
    with connection() as conn:
        conn.execute(f"UPDATE {table} SET {', '.join(f'{key} = ?' for key in keys)} WHERE id = ?", (*cells, row_id))
