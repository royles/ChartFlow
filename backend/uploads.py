"""Data a person brings into a chat: CSV pasted into the question or attached as a file.

An upload is parsed once, typed column by column, and kept in a staging table of the app's own database. It belongs to
one user and, once used, to one chat. It is never added to the shared catalog and expires after a while.

Queries may read it as an ordinary table named `uploaded_<name>`:
- a query over uploads alone runs in a private in-memory DuckDB, so the warehouse is not involved;
- a query that also reads warehouse tables gets the rows inlined as a leading WITH clause, so no write access to the
  warehouse is needed and nothing is left behind.
The SQL guard still checks every query. Only rows the person supplied are ever inlined, never rows from a model.
"""

import csv
import datetime as dt
import io
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone

import sqlglot

from backend import advanced, db, dialects, security
from backend.datashape import column_dtype, jsonable
from backend.errors import BadRequest, NotFound

MAX_BYTES = 5_000_000
MAX_COLUMNS = 100
BLEND_LIMIT = {"impala": 1000}  # Impala has no inline VALUES table, so each row becomes a SELECT in a UNION ALL
PREFIX = "uploaded_"

_NULLS = {"", "na", "n/a", "nan", "null", "none", "nil", "-", "--"}
_RESERVED = {
    "date", "time", "timestamp", "year", "month", "day", "hour", "order", "group", "table", "select", "from", "where", "user",
    "values", "key", "value", "left", "right", "by", "index", "count", "sum", "min", "max", "avg", "limit", "rank", "row", "type",
    "default", "end", "case", "when", "then", "else", "interval", "position", "primary", "references", "range", "all", "and", "or",
}
_INT = re.compile(r"^[+-]?(0|[1-9]\d{0,17})$")
_INT_GROUPED = re.compile(r"^[+-]?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$")
_FLOAT = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
_CURRENCY = re.compile(r"^([+-]?)\s*[£$€¥]\s*([\d,]*\.?\d+)$")
_SLASH = re.compile(r"^(\d{1,2})[/.](\d{1,2})[/.](\d{4})$")
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%d %B %Y", "%B %d, %Y", "%Y%m%d")
_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")
_DELIMITERS = [",", "\t", ";", "|"]
_lock = threading.Lock()


# --- reading text -----------------------------------------------------------------------------

def parse(content: str, label: str = "", taken: tuple = ()) -> dict:
    """Read CSV (comma, tab, semicolon or pipe separated) into typed columns and rows. Raises BadRequest."""
    text = str(content or "").lstrip("\ufeff")
    if len(text.encode("utf-8", "ignore")) > MAX_BYTES:
        raise BadRequest(f"That file is larger than {MAX_BYTES // 1_000_000} MB. Upload a smaller extract or aggregate it first.")
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        raise BadRequest("The data needs a header row and at least one row of values.")
    delimiter = _delimiter(lines)
    records = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter))
    header, body = [cell.strip() for cell in records[0]], records[1:]
    width = len(header)
    if width < 1 or width > MAX_COLUMNS:
        raise BadRequest(f"The data has {width} columns. Between 1 and {MAX_COLUMNS} are supported.")
    ragged = sum(1 for row in body if len(row) != width)
    if ragged > max(1, len(body) // 5):
        raise BadRequest(f"{ragged} of {len(body)} rows do not have {width} values. Check the separator and quoting.")
    limit = row_limit()
    if len(body) > limit:
        raise BadRequest(f"The data has {len(body):,} rows. The most allowed is {limit:,}. Upload fewer rows, or raise the limit in Advanced.")
    body = [(row + [""] * width)[:width] for row in body]

    names = _names(header)
    columns, rows = [], [[] for _ in body]
    for index, name in enumerate(names):
        cells = [row[index].strip() for row in body]
        kind, values = _infer(cells)
        columns.append({"name": name, "label": header[index] or name, "type": kind})
        for target, value in zip(rows, values):
            target.append(value)
    return {"table": _table_name(label, taken), "label": label or "pasted data", "columns": columns, "rows": rows}


def _delimiter(lines: list[str]) -> str:
    best, score = ",", (-1, -1)
    for delimiter in _DELIMITERS:
        counts = [len(next(csv.reader([line], delimiter=delimiter), [])) for line in lines[:30]]
        common = max(set(counts), key=counts.count)
        if common < 2 and delimiter != ",":
            continue
        found = (counts.count(common), common)
        if found > score:
            best, score = delimiter, found
    return best


def _names(header: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for position, raw in enumerate(header, 1):
        name = re.sub(r"[^0-9a-z]+", "_", raw.lower()).strip("_") or f"column_{position}"
        if name[0].isdigit():
            name = "c_" + name
        if name in _RESERVED:
            name += "_value"
        seen[name] = seen.get(name, 0) + 1
        out.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return out


def _table_name(label: str, taken: tuple) -> str:
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", label or "")
    slug = re.sub(r"[^0-9a-z]+", "_", stem.lower()).strip("_")[:40] or "data"
    name = PREFIX + slug
    number = 2
    while name in taken:
        name = f"{PREFIX}{slug}_{number}"
        number += 1
    return name


def _infer(cells: list[str]) -> tuple[str, list]:
    """The column's type and its values converted to JSON-safe Python values."""
    present = [cell for cell in cells if cell.lower() not in _NULLS]
    if not present:
        return "VARCHAR", [None] * len(cells)
    for kind, convert in (("BOOLEAN", _bool), ("BIGINT", _integer), ("DOUBLE", _number), ("DATE", _dates(present)), ("TIMESTAMP", _stamp)):
        try:
            converted = [convert(cell) for cell in present]
        except (ValueError, TypeError, ArithmeticError):
            continue
        values = iter(converted)
        return kind, [None if cell.lower() in _NULLS else next(values) for cell in cells]
    return "VARCHAR", [None if cell.lower() in _NULLS else cell for cell in cells]


def _bool(cell: str) -> bool:
    lowered = cell.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    raise ValueError(cell)


def _clean_number(cell: str) -> str:
    found = _CURRENCY.match(cell)
    if found:
        cell = found.group(1) + found.group(2)
    if _INT_GROUPED.match(cell):
        cell = cell.replace(",", "")
    return cell


def _integer(cell: str) -> int:
    cell = _clean_number(cell)
    if not _INT.match(cell):
        raise ValueError(cell)
    return int(cell)


def _number(cell: str) -> float:
    cell = _clean_number(cell)
    if not _FLOAT.match(cell) or re.match(r"^[+-]?0\d+$", cell):
        raise ValueError(cell)  # 007 is a code, not a number
    value = float(cell)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(cell)
    return value


def _dates(present: list[str]):
    """A converter for dates. Slash dates are day first unless the values show month first."""
    slashes = [_SLASH.match(cell) for cell in present]
    month_first = all(slashes) and any(int(m.group(2)) > 12 for m in slashes) and not any(int(m.group(1)) > 12 for m in slashes)

    def convert(cell: str) -> str:
        found = _SLASH.match(cell)
        if found:
            first, second, year = (int(part) for part in found.groups())
            day, month = (second, first) if month_first else (first, second)
            return dt.date(year, month, day).isoformat()
        for pattern in _DATE_FORMATS:
            try:
                return datetime.strptime(cell, pattern).date().isoformat()
            except ValueError:
                continue
        raise ValueError(cell)

    return convert


def _stamp(cell: str) -> str:
    found = _STAMP.match(cell)
    if not found:
        raise ValueError(cell)
    day, clock, seconds, fraction, _zone = found.groups()
    return f"{day} {clock}{seconds or ':00'}{fraction or ''}"


# --- pasted data ------------------------------------------------------------------------------

def extract(question: str) -> tuple[str, str]:
    """Split a question into its words and any table of values pasted into it. The table is '' when there is none."""
    lines = str(question or "").splitlines()
    best: tuple[int, int] | None = None
    for delimiter in _DELIMITERS:
        counts = [len(next(csv.reader([line], delimiter=delimiter), [])) if line.strip() else 0 for line in lines]
        start = 0
        while start < len(lines):
            width = counts[start]
            end = start
            while width >= 2 and end + 1 < len(lines) and counts[end + 1] == width:
                end += 1
            if width >= 2 and end - start + 1 >= 3 and _looks_like_table(lines[start : end + 1], delimiter):
                if best is None or end - start > best[1] - best[0]:
                    best = (start, end)
            start = end + 1
    if best is None:
        return str(question or "").strip(), ""
    start, end = best
    words = "\n".join(lines[:start] + lines[end + 1 :]).strip()
    return words, "\n".join(lines[start : end + 1])


def _looks_like_table(block: list[str], delimiter: str) -> bool:
    rows = list(csv.reader(block, delimiter=delimiter))
    if any(len(cell) > 60 for row in rows for cell in row):
        return False
    header = [cell.strip() for cell in rows[0]]
    if not (all(header) and len({cell.lower() for cell in header}) == len(header)):
        return False
    has_value = any(_is_value(cell.strip()) for row in rows[1:] for cell in row)
    return has_value or len(block) >= 4  # three lines of words with commas are a sentence, not a table


def _is_value(cell: str) -> bool:
    try:
        _number(cell)
        return True
    except ValueError:
        pass
    try:
        _dates([cell])(cell)
        return True
    except ValueError:
        return False


# --- the staging area -------------------------------------------------------------------------

def row_limit() -> int:
    return max(1, int(advanced.get("upload_max_rows")))


def _owner() -> str:
    return security.current_user()


def purge() -> None:
    """Delete uploads nobody has used for a while."""
    hours = int(advanced.get("upload_retention_hours"))
    if hours > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(microsecond=0).isoformat()
        db.execute("DELETE FROM uploads WHERE used_at < ?", (cutoff,))


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def stage(content: str, label: str = "", conversation_id: str = "", taken: tuple | None = None) -> dict:
    """Parse and keep an upload for the signed-in user. Returns its public description.

    `taken` replaces the table names to avoid, for a request that must not be affected by earlier uploads.
    """
    purge()
    with _lock:
        taken = tuple(item["table_name"] for item in _mine(conversation_id)) if taken is None else taken
        parsed = parse(content, label, taken)
        upload_id = str(uuid.uuid4())
        stamp = _now()
        db.insert("uploads", {
            "id": upload_id, "username": _owner(), "conversation_id": conversation_id or None, "table_name": parsed["table"],
            "label": parsed["label"][:200], "columns": parsed["columns"], "data": parsed["rows"], "row_count": len(parsed["rows"]),
            "created_at": stamp, "used_at": stamp,
        })
    return public(db.one("SELECT * FROM uploads WHERE id = ?", (upload_id,)))


def _mine(conversation_id: str = "") -> list[dict]:
    """The caller's uploads not yet attached to a chat, plus those of the given chat."""
    return db.many(
        "SELECT * FROM uploads WHERE username = ? AND (conversation_id IS NULL OR conversation_id = ?) ORDER BY created_at, rowid",
        (_owner(), conversation_id or ""),
    )


def names_for(conversation_id: str, ids: list | tuple = ()) -> list[str]:
    """The table names this chat (and the uploads named in a request) already use, and no one else's."""
    wanted = {str(item) for item in ids or ()}
    return [
        row["table_name"] for row in _mine(conversation_id)
        if row["conversation_id"] == (conversation_id or "-") or row["id"] in wanted
    ]


def resolve(conversation_id: str, ids: list | tuple = ()) -> list[dict]:
    """Every upload this question may use: the chat's own, plus the named ones that are the caller's."""
    purge()
    wanted = {str(item) for item in ids or ()}
    found = [row for row in _mine(conversation_id) if row["conversation_id"] == (conversation_id or "-") or row["id"] in wanted]
    missing = wanted - {row["id"] for row in found}
    if missing:
        raise BadRequest("An uploaded file is no longer available. Attach it again.")
    if found:
        stamp = _now()
        for row in found:
            db.execute("UPDATE uploads SET used_at = ? WHERE id = ?", (stamp, row["id"]))
    return found


def attach(rows: list[dict], conversation_id: str) -> None:
    for row in rows:
        db.execute("UPDATE uploads SET conversation_id = ? WHERE id = ? AND conversation_id IS NULL", (conversation_id, row["id"]))


def for_chat(conversation_id: str) -> list[dict]:
    rows = db.many("SELECT * FROM uploads WHERE username = ? AND conversation_id = ? ORDER BY created_at, rowid", (_owner(), conversation_id))
    return [public(row) for row in rows]


def remove(upload_id: str) -> None:
    if not db.execute("DELETE FROM uploads WHERE id = ? AND username = ?", (upload_id, _owner())):
        raise NotFound("That upload no longer exists.")


def discard(rows: list[dict]) -> None:
    """Delete uploads that served one request and are not needed again."""
    for row in rows:
        db.execute("DELETE FROM uploads WHERE id = ? AND username = ?", (row["id"], _owner()))


def remove_chat(conversation_id: str) -> None:
    db.execute("DELETE FROM uploads WHERE conversation_id = ?", (conversation_id,))


def public(row: dict, preview: int = 5) -> dict:
    return {
        "id": row["id"], "table": row["table_name"], "label": row["label"], "row_count": row["row_count"],
        "columns": [{"name": c["name"], "label": c["label"], "type": c["type"]} for c in row["columns"]],
        "preview": row["data"][:preview],
    }


# --- what the planner and the guard see -------------------------------------------------------

def as_tables(rows: list[dict], alone: bool = False) -> list[dict]:
    """The uploads in the shape of catalog tables, for the prompt. `alone` leaves out any mention of joining to other tables."""
    out = []
    for row in rows:
        names = [c["name"] for c in row["columns"]]
        out.append({
            "id": "upload:" + row["id"], "schema": "", "table": row["table_name"], "qualified": row["table_name"],
            "description": f"provided by the person from {row['label']!r}, {row['row_count']} rows; real data"
                           + ("" if alone else ", join it to other tables only on columns that hold the same kind of value"),
            "columns": [
                {"name": c["name"], "type": c["type"], "comment": f"column {c['label']!r}" if c["label"] != c["name"] else ""}
                for c in row["columns"]
            ],
            "sample": [dict(zip(names, record)) for record in row["data"][:2]],
        })
    return out


def allowed(rows: list[dict]) -> list[dict]:
    return [
        {"schema_name": "", "table_name": row["table_name"], "columns": [{"name": c["name"], "type": c["type"]} for c in row["columns"]]}
        for row in rows
    ]


# --- running queries over uploads -------------------------------------------------------------

def run(source: dict, checked, staged: list[dict], cap: int, timeout: int, run_remote) -> dict:
    """Run a checked query that reads uploads. `run_remote(sql)` runs SQL in the warehouse."""
    used = {name for schema, name in checked.tables if not schema}
    chosen = [row for row in staged if row["table_name"] in used]
    only_uploads = all(not schema for schema, _name in checked.tables)
    if only_uploads:
        try:
            return _run_local(chosen, checked.sql, source["dialect"], cap, timeout)
        except BadRequest:
            raise
        except Exception as exc:  # the SQL did not translate or run in DuckDB: let the warehouse try
            local_error = str(exc).splitlines()[0][:200]
        try:
            return run_remote(with_uploads(checked.sql, chosen, source["dialect"]))
        except BadRequest as exc:
            raise BadRequest(f"The query over the uploaded data failed: {local_error}") from exc
    return run_remote(with_uploads(checked.sql, chosen, source["dialect"]))


def _run_local(chosen: list[dict], sql: str, dialect: str, cap: int, timeout: int) -> dict:
    import duckdb

    started = datetime.now()
    read = dialects.get(dialect)["sqlglot"]
    translated = sqlglot.transpile(sql, read=read, write="duckdb")[0]
    conn = duckdb.connect(":memory:")
    timer = threading.Timer(timeout, conn.interrupt) if timeout else None
    try:
        for row in chosen:
            columns = ", ".join(f'"{c["name"]}" {c["type"]}' for c in row["columns"])
            conn.execute(f'CREATE TABLE "{row["table_name"]}" ({columns})')
            marks = ", ".join("?" for _ in row["columns"])
            conn.executemany(f'INSERT INTO "{row["table_name"]}" VALUES ({marks})', row["data"])
        if timer:
            timer.start()
        try:
            cursor = conn.execute(translated)
            fetched = cursor.fetchmany(cap + 1)
        except duckdb.InterruptException:
            raise BadRequest(f"The query ran for more than {timeout} seconds and was cancelled.") from None
        names = [str(item[0]) for item in cursor.description]
    finally:
        if timer:
            timer.cancel()
        conn.close()
    truncated = len(fetched) > cap
    fetched = fetched[:cap]
    return {
        "columns": [{"name": name, "dtype": column_dtype([row[i] for row in fetched])} for i, name in enumerate(names)],
        "rows": [[jsonable(value) for value in row] for row in fetched],
        "truncated": truncated,
        "elapsed_ms": int((datetime.now() - started).total_seconds() * 1000),
    }


def with_uploads(sql: str, chosen: list[dict], dialect: str) -> str:
    """The query with the uploaded rows inlined as leading WITH items."""
    limit = BLEND_LIMIT.get(dialect, row_limit())
    for row in chosen:
        if row["row_count"] > limit:
            raise BadRequest(
                f"{row['table_name']} has {row['row_count']:,} rows, more than can be combined with {dialects.get(dialect)['label']} data "
                f"({limit:,}). Upload fewer rows, or ask about the upload on its own."
            )
    items = ",\n".join(f"{row['table_name']} AS (\n{_inline(row, dialect)}\n)" for row in chosen)
    leading = re.match(r"^\s*WITH\s+(RECURSIVE\s+)?", sql, flags=re.IGNORECASE)
    if leading:
        return f"WITH {leading.group(1) or ''}{items},\n{sql[leading.end():]}"
    return f"WITH {items}\n{sql}"


def _inline(row: dict, dialect: str) -> str:
    quote = "`" if dialect == "impala" else '"'
    names = [c["name"] for c in row["columns"]]
    cells = [[_literal(value, c["type"], dialect) for value, c in zip(record, row["columns"])] for record in row["data"]]
    if not cells:
        raise BadRequest(f"{row['table_name']} has no rows.")
    if dialect == "impala":
        selects = [
            "SELECT " + ", ".join(f"{cell} AS {quote}{name}{quote}" for cell, name in zip(record, names)) for record in cells
        ]
        return "\nUNION ALL\n".join(selects)
    values = ",\n".join("(" + ", ".join(record) + ")" for record in cells)
    return f"SELECT * FROM (VALUES\n{values}\n) AS u({', '.join(quote + n + quote for n in names)})"


def _literal(value, kind: str, dialect: str) -> str:
    if value is None:
        return f"CAST(NULL AS {kind})"
    if kind == "BOOLEAN":
        return "TRUE" if value else "FALSE"
    if kind == "BIGINT":
        return f"CAST({int(value)} AS BIGINT)"
    if kind == "DOUBLE":
        return f"CAST({float(value)!r} AS DOUBLE)"
    text = str(value).replace("\x00", "")
    if dialect == "impala":
        text = text.replace("\\", "\\\\")
    text = text.replace("'", "''")
    if kind in ("DATE", "TIMESTAMP"):
        return f"CAST('{text}' AS {kind})"
    return f"CAST('{text}' AS VARCHAR)"
