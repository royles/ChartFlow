"""The table catalog of a data source, and finding the tables a question is about.

Refreshing reads the warehouse's own metadata (schemas, tables, columns) and a
few sample rows per table. Finding data is plain keyword matching over table
names, column names, comments and sample values, with a small list of everyday
synonyms. No embeddings or vector index: warehouse schemas are small and their
names carry the meaning.
"""

import re
import uuid
from datetime import datetime, timezone

from backend import coltypes, db, progress, security, starters, warehouse
from backend.errors import BadRequest, Forbidden, NotFound

MAX_TABLES = 300
SAMPLE_ROWS = 3

_STOP = set(
    "a an the of in on for to from by with and or is are was were be been what which who whom whose how many much "
    "show me give list get find display plot chart graph draw visualise visualize please can you i we our my their "
    "total number count per each all any over under between vs versus compare comparison trend trends top bottom "
    "highest lowest best worst last this that these those it its as at into than then there here do does did "
    "latest recent break down breakdown split".split()
)
_SYNONYMS = {
    "revenue": ["sale", "income", "turnover", "amount", "gmv"],
    "sale": ["revenue", "order", "turnover"],
    "profit": ["margin", "cost", "revenue"],
    "customer": ["client", "buyer", "account", "user"],
    "product": ["item", "sku", "article", "good"],
    "store": ["shop", "branch", "outlet", "location"],
    "region": ["area", "territory", "zone", "country", "geo"],
    "date": ["day", "time", "timestamp", "period"],
    "month": ["date", "period"],
    "year": ["date", "period"],
    "quantity": ["unit", "qty", "volume"],
    "unit": ["quantity", "qty"],
    "category": ["type", "group", "class", "segment"],
    "channel": ["source", "medium"],
    "price": ["cost", "amount", "rate"],
    "employee": ["staff", "worker", "person"],
}


def tokens(text: str) -> list[str]:
    out = []
    for word in re.split(r"[^A-Za-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))):
        word = word.lower()
        if len(word) < 2 or word in _STOP or word.isdigit():
            continue
        out.append(_stem(word))
    return out


def _stem(word: str) -> str:
    for suffix, replacement in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: len(word) - len(suffix)] + replacement
    return word


# --- refreshing -------------------------------------------------------------------------------

def refresh(source: dict, progress_id: str = "") -> dict:
    """Re-read the warehouse's tables and columns. Switched-on tables and descriptions are kept."""
    if not security.owns(source.get("owner", "")):
        raise Forbidden("Only the owner or an admin can refresh this data source.")
    progress.start(progress_id, source["name"])
    try:
        return _refresh(source, progress_id)
    except Exception as exc:
        progress.update(progress_id, phase="failed", error=str(exc))
        raise


def _refresh(source: dict, progress_id: str) -> dict:
    from backend import sample_warehouse

    kind, config = source["kind"], source["config"] or {}
    schemas = warehouse.schemas_of(kind, config)
    if not schemas:
        raise BadRequest("Choose at least one database or schema to read tables from.")
    found: list[tuple[str, str]] = []
    for schema in schemas:
        for table in warehouse.list_tables(source, schema):
            found.append((schema, table))
    if len(found) > MAX_TABLES:
        raise BadRequest(
            f"Those schemas hold {len(found)} tables. The limit is {MAX_TABLES}. Choose fewer schemas, or one that is more specific."
        )
    progress.update(progress_id, phase="describing", tables=len(found))
    existing = {(row["schema_name"], row["table_name"]): row for row in db.many("SELECT * FROM catalog_tables WHERE source_id = ?", (source["id"],))}
    seen = set()
    for done, (schema, table) in enumerate(found, start=1):
        progress.update(progress_id, current=f"{schema}.{table}", described=done - 1)
        note = ""
        try:
            columns = warehouse.describe_table(source, schema, table)
        except BadRequest as exc:
            columns, note = [], str(exc)
        sample = _sample(source, schema, table) if columns else []
        row = existing.get((schema, table))
        if row:
            db.update("catalog_tables", row["id"], {"columns": columns, "sample": sample})
        else:
            description = sample_warehouse.SAMPLE_DESCRIPTIONS.get(table, "") if kind == "sample" else ""
            db.insert(
                "catalog_tables",
                {"id": str(uuid.uuid4()), "source_id": source["id"], "schema_name": schema, "table_name": table, "included": 1,
                 "description": description or note, "columns": columns, "sample": sample},
            )
        seen.add((schema, table))
    for key, row in existing.items():
        if key not in seen:
            db.execute("DELETE FROM catalog_tables WHERE id = ?", (row["id"],))
    db.update("data_sources", source["id"], {"refreshed_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()})
    progress.update(progress_id, phase="done", described=len(found))
    if kind != "sample":
        starters.schedule(source["id"])
    return {"tables": len(found)}


def _sample(source: dict, schema: str, table: str) -> list[dict]:
    sql = f"SELECT * FROM {warehouse.qualified_name(source, schema, table)} LIMIT {SAMPLE_ROWS}"
    try:
        out = warehouse.run(source, sql, SAMPLE_ROWS, timeout=30)
    except BadRequest:
        return []
    names = [column["name"] for column in out["columns"]]
    return [{name: _trim(value) for name, value in zip(names, row)} for row in out["rows"]]


def _trim(value):
    return value[:60] + "…" if isinstance(value, str) and len(value) > 60 else value


# --- reading ----------------------------------------------------------------------------------

def tables_of(source_id: str, included_only: bool = False) -> list[dict]:
    clause = " AND included = 1" if included_only else ""
    return db.many(f"SELECT * FROM catalog_tables WHERE source_id = ?{clause} ORDER BY schema_name, table_name", (source_id,))


def get_table(source_id: str, table_id: str) -> dict:
    row = db.one("SELECT * FROM catalog_tables WHERE id = ? AND source_id = ?", (table_id, source_id))
    if row is None:
        raise NotFound("Table not found.")
    return row


def public_table(row: dict, source: dict | None = None, with_sample: bool = True) -> dict:
    out = {
        "id": row["id"], "schema": row["schema_name"], "table": row["table_name"], "included": bool(row["included"]),
        "description": row["description"],
        "columns": [{**column, "kind": coltypes.kind_of(column.get("type"))} for column in row["columns"] or []],
    }
    if source is not None:
        out["qualified"] = warehouse.qualified_name(source, row["schema_name"], row["table_name"])
    if with_sample:
        out["sample"] = row["sample"] or []
    return out


# --- finding the right data ------------------------------------------------------------------

def find(source: dict, question: str, limit: int = 6) -> dict:
    """The tables most likely to hold the answer, best first, with the columns that matched."""
    tables = tables_of(source["id"], included_only=True)
    wanted = tokens(question)
    expanded: dict[str, float] = {}
    origin: dict[str, set[str]] = {}
    for word in wanted:
        expanded[word] = max(expanded.get(word, 0), 1.0)
        origin.setdefault(word, set()).add(word)
        for synonym in _SYNONYMS.get(word, []):
            expanded[_stem(synonym)] = max(expanded.get(_stem(synonym), 0), 0.5)
            origin.setdefault(_stem(synonym), set()).add(word)

    scored = []
    for row in tables:
        name_tokens = set(tokens(row["table_name"]))
        description_tokens = set(tokens(row["description"]))
        score, matched = 0.0, []
        covered: set[str] = set()
        for column in row["columns"] or []:
            column_tokens = set(tokens(column["name"])) | set(tokens(column.get("comment", "")))
            hit = sum(weight for word, weight in expanded.items() if word in column_tokens)
            for word in expanded:
                if word in column_tokens:
                    covered |= origin[word]
            if hit:
                score += 2.0 * hit
                matched.append(column["name"])
        for word, weight in expanded.items():
            if word in name_tokens:
                score += 3.0 * weight
                covered |= origin[word]
            if word in description_tokens:
                score += 1.5 * weight
                covered |= origin[word]
        sample_words: set[str] = set()
        for record in row["sample"] or []:
            for value in record.values():
                if isinstance(value, str):
                    sample_words.update(tokens(value))
        score += sum(1.0 * weight for word, weight in expanded.items() if word in sample_words)
        scored.append((score, row, matched, len(covered)))
    scored.sort(key=lambda item: (-item[0], item[1]["table_name"]))
    out = []
    for score, row, matched, covered in scored[: max(1, int(limit))]:
        item = public_table(row, source)
        item["score"] = round(score, 2)
        item["matched_columns"] = matched
        item["coverage"] = round(covered / len(set(wanted)), 2) if wanted else 0.0
        out.append(item)
    best = max((item["coverage"] for item in out), default=0.0)
    match = "none" if best == 0 else "weak" if best < WEAK_COVERAGE else "good"
    return {
        "tables": out, "joins": _joins(out), "matched": bool(wanted) and any(item["score"] > 0 for item in out),
        "match": match, "match_note": _match_note(match),
    }


WEAK_COVERAGE = 0.5  # share of the question's key words a table must account for to count as a good match


def _match_note(match: str) -> str:
    if match == "good":
        return "At least one table covers most of the question."
    return (
        ("No table matches the question. " if match == "none" else "Only a weak match: few of the question's words appear in any table. ")
        + "Do not chart these tables just because they exist. If the question or the conversation already contains the data "
        "(numbers, a table, a list of values), call chart_data with it instead. Otherwise tell the user the data source "
        "does not hold this data and ask what to use."
    )


def _joins(tables: list[dict]) -> list[dict]:
    """Columns shared by name between the tables found: the likely join keys."""
    by_column: dict[str, list[str]] = {}
    for table in tables:
        label = f"{table['schema']}.{table['table']}" if table["schema"] else table["table"]
        for column in table["columns"]:
            by_column.setdefault(column["name"].lower(), []).append(label)
    return [
        {"column": column, "tables": labels}
        for column, labels in sorted(by_column.items())
        if len(labels) > 1 and column.endswith(("id", "key", "code"))
    ]


def schema_text(tables: list[dict], with_samples: bool = True) -> str:
    """The tables as plain text for a prompt."""
    lines = []
    for table in tables:
        header = table.get("qualified") or table["table"]
        lines.append(f"TABLE {header}" + (f" -- {table['description']}" if table.get("description") else ""))
        for column in table["columns"]:
            comment = f" -- {column['comment']}" if column.get("comment") else ""
            lines.append(f"  {column['name']} {column['type']}{comment}")
        if with_samples and table.get("sample"):
            lines.append("  sample rows: " + "; ".join(str(record) for record in table["sample"][:2]))
        lines.append("")
    return "\n".join(lines).strip()
