"""Suggested first questions for a data source, written in everyday words.

When a data source's catalog is read, the tables and columns are scanned and a few high-level questions are suggested, so a
new chat does not start empty. With an LLM set, it writes the questions from the schema; without one, a basic version is
built from the column names. Either way the questions use business words, never table or column names.
"""

import logging
import re
import threading
from datetime import datetime, timezone

from backend import catalog, db, model_settings, models, planner

log = logging.getLogger("chartflow")

COUNT = 4
SAMPLE_QUESTIONS = [
    "Show revenue by month",
    "Which regions earn the most revenue?",
    "Compare revenue by product category and channel",
    "Is there a link between discount and quantity per order?",
]

_PROMPT = """You are helping a business user start exploring a data source they have just connected.

Here are its tables and columns, with a few example rows. These names are technical; the reader never sees them.

{schema}

Write {count} high-level questions this data could answer with a chart. Rules:
- Use everyday business language, as a manager would say it. Rename technical names into meaning: say "customers", not "dim_cust"; "order value", not "ord_amt".
- Never use a table name, column name, underscore, abbreviation from the schema, SQL or file name.
- Each question must be answerable from the data above with one chart: a trend over time, a comparison between groups, a ranking, a share of a whole, or a relationship between two measures.
- Mix the kinds. Cover different parts of the data. Keep each under 90 characters, ending with a question mark or as a short instruction like "Show ...".
- Do not invent facts, numbers or values.

Reply with ONE JSON object and nothing else: {{"questions": ["...", "..."]}}"""

_inflight: set[str] = set()
_lock = threading.Lock()


def get(source: dict) -> dict:
    """The stored suggestions: {questions, origin, state} where state is ready, generating or none."""
    stored = source.get("starters") or {}
    questions = list(stored.get("questions") or [])
    origin = stored.get("origin") or ""
    if not questions and source["kind"] == "sample":
        questions, origin = SAMPLE_QUESTIONS, "curated"
    with _lock:
        working = source["id"] in _inflight
    return {"questions": questions, "origin": origin, "state": "generating" if working else ("ready" if questions else "none")}


def schedule(source_id: str) -> None:
    """Make the suggestions in the background; the chat page picks them up when ready."""
    with _lock:
        if source_id in _inflight:
            return
        _inflight.add(source_id)
    threading.Thread(target=_run, args=(source_id,), daemon=True, name="starters").start()


def _run(source_id: str) -> None:
    try:
        make(source_id)
    except Exception:
        log.exception("Could not suggest questions for data source %s", source_id)
    finally:
        with _lock:
            _inflight.discard(source_id)


def make(source_id: str) -> dict:
    """Scan the catalog, write the questions and store them."""
    source = db.one("SELECT * FROM data_sources WHERE id = ?", (source_id,))
    if source is None:
        return {"questions": [], "origin": ""}
    tables = [catalog.public_table(row, source) for row in catalog.tables_of(source_id, included_only=True)]
    tables = [table for table in tables if table["columns"]]
    questions, origin = [], "basic"
    if tables:
        cfg = model_settings.load()
        if model_settings.llm_enabled(cfg):
            try:
                questions = _from_model(cfg, tables)
                origin = "llm"
            except Exception as exc:
                log.warning("The model could not suggest questions: %s", exc)
        if len(questions) < 2:
            questions, origin = basic(tables)[:COUNT], "basic"
    stored = {"questions": questions, "origin": origin, "made_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}
    db.update("data_sources", source_id, {"starters": stored})
    return stored


# --- with a model -----------------------------------------------------------------------------

def _from_model(cfg: dict, tables: list[dict]) -> list[str]:
    shown = sorted(tables, key=lambda table: len(table["columns"]), reverse=True)[:12]
    for table in shown:
        table["columns"] = table["columns"][:30]
    reply = models.generate(cfg, _PROMPT.format(schema=catalog.schema_text(shown), count=COUNT))
    raw = planner.parse_json(reply).get("questions") or []
    technical = _technical_names(tables)
    out: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        text = " ".join(str(item).split()).strip(" -*\"'")
        if 8 <= len(text) <= 140 and not _is_technical(text, technical) and text.lower() not in {q.lower() for q in out}:
            out.append(text)
    return out[:COUNT]


def _technical_names(tables: list[dict]) -> set[str]:
    """Table and column names that mean nothing to a business reader: with underscores, digits or run-together words."""
    names = set()
    for table in tables:
        names.add(table["table"].lower())
        for column in table["columns"]:
            names.add(str(column["name"]).lower())
    return {name for name in names if re.search(r"[_\d]", name) or name.startswith(("dim", "fact", "tbl", "stg"))}


def _is_technical(text: str, technical: set[str]) -> bool:
    lowered = text.lower()
    if re.search(r"[_`]|\w\.\w", text) or re.search(r"\b(select|from|join|schema|table|column)\b", lowered):
        return True
    return any(re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", lowered) for name in technical)


# --- without a model --------------------------------------------------------------------------

_PREFIXES = re.compile(r"^(dim|fact|fct|tbl|stg|vw|v|t|raw|src)_", re.I)
_ID = re.compile(r"(^id$|_id$|_key$|^key$|_uuid$|^uuid$|_sk$|_code$|^code$)", re.I)
_MONEY = re.compile(r"(rev|sales|amount|amt|price|cost|profit|spend|income|total|value|fee|balance|margin|ltv)", re.I)
_GROUPING = re.compile(r"(region|category|segment|type|status|channel|country|city|state|group|class|department|brand|tier|level|gender)", re.I)
_FREE_TEXT = re.compile(r"(name|title|description|email|address|phone|url|text|comment|note|label)", re.I)
_UNITS = {"rev": "revenue", "qty": "quantity", "amt": "amount", "cust": "customer", "prod": "product", "ord": "order", "dt": "date", "num": "number",
          "pct": "percentage", "avg": "average", "cnt": "count", "addr": "address", "desc": "description", "cat": "category"}


def words(name: str) -> str:
    """A table or column name as plain words: 'dim_cust_region' -> 'customer region'."""
    text = _PREFIXES.sub("", str(name))
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).replace("_", " ").replace("-", " ")
    parts = [_UNITS.get(part.lower(), part.lower()) for part in text.split() if part]
    return " ".join(parts)


def _qualified(table: str, column: str) -> str:
    """'category' in a products table reads better as 'product category'."""
    label, noun = words(column), words(table)
    singular = noun[:-3] + "y" if noun.endswith("ies") else noun[:-1] if noun.endswith("s") and not noun.endswith("ss") else noun
    return label if not singular or singular in label else f"{singular} {label}"


def basic(tables: list[dict]) -> list[str]:
    """A few questions built from the shape of each table, in plain words, taking turns across tables."""
    from backend.coltypes import kind_of

    per_table: list[list[str]] = []
    for table in sorted(tables, key=lambda item: len(item["columns"]), reverse=True):
        columns = [c for c in table["columns"] if not _ID.search(c["name"])]
        measures = [c for c in columns if kind_of(c.get("type")) == "numeric"]
        dates = [c for c in columns if kind_of(c.get("type")) == "temporal"]
        labels = [c for c in columns if kind_of(c.get("type")) in ("text", "boolean")]
        labels.sort(key=lambda c: 0 if _GROUPING.search(c["name"]) else (2 if _FREE_TEXT.search(c["name"]) else 1))
        labels = [c for c in labels if not _FREE_TEXT.search(c["name"]) or _GROUPING.search(c["name"])]
        measures.sort(key=lambda c: 0 if _MONEY.search(c["name"]) else 1)
        mine: list[str] = []
        if measures and dates:
            mine.append(f"How has {words(measures[0]['name'])} changed over time?")
        if measures and labels:
            mine.append(f"Which {_qualified(table['table'], labels[0]['name'])} has the highest {words(measures[0]['name'])}?")
        if len(labels) >= 2 and measures:
            mine.append(f"Compare {words(measures[0]['name'])} by {_qualified(table['table'], labels[0]['name'])} and {words(labels[1]['name'])}")
        if len(measures) >= 2:
            mine.append(f"Is there a link between {words(measures[0]['name'])} and {words(measures[1]['name'])}?")
        if labels and not measures:
            mine.append(f"How many {words(table['table'])} are there in each {words(labels[0]['name'])}?")
        if mine:
            per_table.append(mine)
    out: list[str] = []
    for rank in range(max((len(mine) for mine in per_table), default=0)):
        for mine in per_table:
            if rank < len(mine) and mine[rank] not in out:
                out.append(mine[rank])
    return out
