"""Everything the app does, in one place. The REST API, the chat and the MCP tools all call these functions.

    find_data      which tables hold the answer to a question
    run_query      run guarded SQL and get the rows with a recommended chart
    make_chart     run SQL and draw it as the chart that fits the data
    ask            question to SQL to chart to explanation, using the built-in LLM
"""

import logging
import re
import time
import uuid
from datetime import datetime, timezone

from backend import advanced, audit, catalog, chats, charts, db, dialects, judge, model_settings, planner, sql_guard, warehouse
from backend.errors import BadRequest, NotFound
from backend.settings import max_rows, query_timeout

log = logging.getLogger("chartflow")

SHOWN_TABLES = 8  # tables put in the prompt in full when the catalog is large
SMALL_CATALOG = 12  # at or below this many tables, all of them go in the prompt


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# --- data sources -----------------------------------------------------------------------------

def resolve(name_or_id: str) -> dict:
    """Find a data source by id, or by exact name when that name is unique."""
    ref = str(name_or_id or "").strip()
    row = db.one("SELECT * FROM data_sources WHERE id = ?", (ref,))
    if row:
        return row
    matches = db.many("SELECT * FROM data_sources WHERE lower(name) = lower(?)", (ref,))
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise NotFound(f"No data source named {ref!r}.")
    raise BadRequest(f"More than one data source is named {ref!r}. Use an id: {', '.join(m['id'] for m in matches)}")


def _counts(source_id: str) -> dict:
    row = db.one("SELECT COUNT(*) AS tables, COALESCE(SUM(included), 0) AS included FROM catalog_tables WHERE source_id = ?", (source_id,))
    return {"table_count": row["tables"], "included_count": int(row["included"])}


def public_source(row: dict) -> dict:
    return {
        "id": row["id"], "name": row["name"], "description": row["description"], "kind": row["kind"], "dialect": row["dialect"],
        "kind_label": warehouse.KINDS[row["kind"]]["label"], "config": row["config"] or {}, "refreshed_at": row["refreshed_at"],
        "created_at": row["created_at"], **warehouse.secrets_status(row["id"]), **_counts(row["id"]),
    }


def list_data_sources() -> list[dict]:
    return [public_source(row) for row in db.many("SELECT * FROM data_sources ORDER BY created_at")]


def get_data_source(ref: str) -> dict:
    return public_source(resolve(ref))


def _name(value) -> str:
    name = str(value or "").strip()
    if not name:
        raise BadRequest("A data source needs a name.")
    if len(name) > 80:
        raise BadRequest("Name must be 80 characters or fewer.")
    return name


def create_data_source(payload: dict) -> dict:
    kind = str(payload.get("kind") or "")
    config = warehouse.check_config(kind, payload.get("config") or {})
    name = _name(payload.get("name"))
    if db.one("SELECT id FROM data_sources WHERE lower(name) = lower(?)", (name,)):
        raise BadRequest(f"A data source named {name!r} already exists.")
    description = str(payload.get("description") or "").strip()
    if len(description) > 500:
        raise BadRequest("Description must be 500 characters or fewer.")
    source_id = str(uuid.uuid4())
    db.insert("data_sources", {
        "id": source_id, "name": name, "description": description, "kind": kind, "dialect": warehouse.KINDS[kind]["dialect"],
        "config": config, "refreshed_at": None, "created_at": _now(),
    })
    warehouse.set_secrets(source_id, payload.get("secrets") or {})
    return public_source(resolve(source_id))


def update_data_source(ref: str, payload: dict) -> dict:
    current = resolve(ref)
    fields: dict = {}
    if "name" in payload:
        name = _name(payload.get("name"))
        clash = db.one("SELECT id FROM data_sources WHERE lower(name) = lower(?) AND id != ?", (name, current["id"]))
        if clash:
            raise BadRequest(f"A data source named {name!r} already exists.")
        fields["name"] = name
    if "description" in payload:
        description = str(payload.get("description") or "").strip()
        if len(description) > 500:
            raise BadRequest("Description must be 500 characters or fewer.")
        fields["description"] = description
    if "config" in payload and current["kind"] != "sample":
        fields["config"] = warehouse.check_config(current["kind"], payload["config"] or {})
    if "secrets" in payload or "clear" in payload:
        warehouse.set_secrets(current["id"], payload.get("secrets") or {}, payload.get("clear") or [])
    db.update("data_sources", current["id"], fields)
    return public_source(resolve(current["id"]))


def delete_data_source(ref: str) -> None:
    current = resolve(ref)
    db.execute("DELETE FROM data_sources WHERE id = ?", (current["id"],))
    db.execute("DELETE FROM conversations WHERE source_id = ?", (current["id"],))
    warehouse.forget(current["id"])


def test_connection(payload: dict) -> dict:
    """Try a connection form before saving. A saved source's secrets are used when the form leaves them blank."""
    kind = str(payload.get("kind") or "")
    config = warehouse.check_config(kind, payload.get("config") or {})
    secrets = {}
    ref = str(payload.get("id") or "")
    if ref:
        secrets = warehouse.get_secrets(resolve(ref)["id"])
    for key in ("password", "token"):
        if str(payload.get("secrets", {}).get(key) or "").strip():
            secrets[key] = str(payload["secrets"][key]).strip()
    return warehouse.test(kind, config, secrets)


def ensure_sample() -> None:
    """The bundled sample warehouse is always available as a data source."""
    if db.one("SELECT id FROM data_sources WHERE kind = 'sample'"):
        return
    source = create_data_source({
        "name": "Sample retail", "kind": "sample", "config": {},
        "description": "Made-up retail sales (orders, products, stores, customers) in DuckDB. Try the app here before connecting a warehouse.",
    })
    catalog.refresh(resolve(source["id"]))


def refresh_catalog(ref: str, progress_id: str = "") -> dict:
    source = resolve(ref)
    catalog.refresh(source, progress_id)
    return get_data_source(source["id"])


# --- tables and exploring ---------------------------------------------------------------------

def list_tables(ref: str) -> list[dict]:
    source = resolve(ref)
    return [catalog.public_table(row, source) for row in catalog.tables_of(source["id"])]


def update_table(ref: str, table_id: str, payload: dict) -> dict:
    source = resolve(ref)
    row = catalog.get_table(source["id"], table_id)
    fields: dict = {}
    if "included" in payload:
        fields["included"] = 1 if payload["included"] else 0
    if "description" in payload:
        description = str(payload.get("description") or "").strip()
        if len(description) > 500:
            raise BadRequest("Description must be 500 characters or fewer.")
        fields["description"] = description
    db.update("catalog_tables", row["id"], fields)
    return catalog.public_table(catalog.get_table(source["id"], table_id), source)


def set_all_tables(ref: str, included: bool) -> list[dict]:
    source = resolve(ref)
    db.execute("UPDATE catalog_tables SET included = ? WHERE source_id = ?", (1 if included else 0, source["id"]))
    return list_tables(source["id"])


def table_preview(ref: str, table_id: str, rows: int = 25) -> dict:
    """Live rows from a table, so the data can be looked at before asking about it."""
    source = resolve(ref)
    row = catalog.get_table(source["id"], table_id)
    limit = max(1, min(int(rows), 200))
    sql = f"SELECT * FROM {warehouse.qualified_name(source, row['schema_name'], row['table_name'])} LIMIT {limit}"
    out = warehouse.run(source, sql, limit, query_timeout())
    return {"sql": sql, "columns": out["columns"], "rows": out["rows"], "elapsed_ms": out["elapsed_ms"]}


def column_values(ref: str, table_id: str, column: str, limit: int = 20) -> dict:
    """The most common values of a column, with their counts, or the range for a number or date."""
    source = resolve(ref)
    row = catalog.get_table(source["id"], table_id)
    names = {c["name"]: c for c in row["columns"] or []}
    if column not in names:
        raise BadRequest(f"{column!r} is not a column of {row['table_name']}.")
    dialect = source["dialect"]
    table = warehouse.qualified_name(source, row["schema_name"], row["table_name"])
    col = dialects.quote(column, dialect)
    limit = max(1, min(int(limit), 100))
    sql = f"SELECT {col} AS value, COUNT(*) AS rows_count FROM {table} GROUP BY {col} ORDER BY COUNT(*) DESC LIMIT {limit}"
    values = warehouse.run(source, sql, limit, query_timeout())
    stats = None
    try:
        stats_sql = f"SELECT MIN({col}) AS min_value, MAX({col}) AS max_value, COUNT({col}) AS non_null, COUNT(*) AS total FROM {table}"
        out = warehouse.run(source, stats_sql, 1, query_timeout())
        stats = dict(zip([c["name"] for c in out["columns"]], out["rows"][0])) if out["rows"] else None
    except BadRequest:
        pass
    return {"column": column, "type": names[column]["type"], "values": values["rows"], "stats": stats, "sql": sql}


def describe_data_source(ref: str) -> dict:
    """Everything an agent needs to write SQL for a source: dialect rules, tables, columns, join keys."""
    source = resolve(ref)
    tables = [catalog.public_table(row, source) for row in catalog.tables_of(source["id"], included_only=True)]
    return {
        "data_source": {"id": source["id"], "name": source["name"], "description": source["description"], "dialect": source["dialect"]},
        "dialect_rules": dialects.rules_text(source["dialect"]),
        "tables": tables,
        "joins": catalog._joins(tables),
        "limits": {"max_rows": max_rows(), "query_timeout_seconds": query_timeout()},
    }


def find_data(ref: str, question: str, limit: int = 6) -> dict:
    source = resolve(ref)
    found = catalog.find(source, question, limit)
    return {"data_source": {"id": source["id"], "name": source["name"], "dialect": source["dialect"]}, **found}


# --- queries and charts -----------------------------------------------------------------------

def _execute(source: dict, sql: str, limit: int = 0) -> dict:
    """Guard and run one query. `limit` 0 means the configured row cap."""
    cap = min(limit, max_rows()) if limit else max_rows()
    allowed = [{"schema_name": r["schema_name"], "table_name": r["table_name"]} for r in catalog.tables_of(source["id"], included_only=True)]
    config = source["config"] or {}
    checked = sql_guard.check(
        sql, source["dialect"], allowed, warehouse.default_schema(source["kind"], config), str(config.get("catalog") or ""), cap
    )
    out = warehouse.run(source, checked.sql, cap, query_timeout())
    out["sql"] = checked.sql
    return out


def _chart_public(plan: dict) -> dict:
    return {key: plan[key] for key in ("type", "reason", "notes", "alternatives", "fields", "title", "description", "profile", "spec")}


def run_query(ref: str, sql: str, max_rows_: int = 0) -> dict:
    """Run guarded SQL. The answer includes the rows and the chart that fits them."""
    source = resolve(ref)
    started = time.monotonic()
    out = _execute(source, sql, int(max_rows_ or 0))
    plan = charts.plan_chart(out["columns"], out["rows"], "")
    return {
        "data_source": {"id": source["id"], "name": source["name"], "dialect": source["dialect"]},
        "sql": out["sql"], "columns": out["columns"], "rows": out["rows"], "row_count": len(out["rows"]),
        "truncated": out["truncated"], "elapsed_ms": int((time.monotonic() - started) * 1000), "chart": _chart_public(plan),
    }


def make_chart(ref: str, sql: str, hint: dict | None = None, question: str = "", source_kind: str = "api") -> dict:
    """Run SQL and draw it as the chart that fits the data, or the type asked for if it fits."""
    source = resolve(ref)
    started = time.monotonic()
    out = _execute(source, sql)
    plan = charts.plan_chart(out["columns"], out["rows"], question, hint or {})
    interaction_id = audit.record({
        "source": source_kind, "source_id": source["id"], "source_name": source["name"], "dialect": source["dialect"],
        "question": question or f"Chart of: {out['sql'][:200]}", "mode": "chart", "sql": out["sql"], "chart_type": plan["type"],
        "chart": _chart_public(plan), "columns": out["columns"], "rows": out["rows"], "row_count": len(out["rows"]),
        "truncated": out["truncated"], "elapsed_ms": int((time.monotonic() - started) * 1000),
        "review": {"checks": judge.accessibility_checks(plan), "llm": None, "status": "none"},
    })
    return {
        "interaction_id": interaction_id, "data_source": {"id": source["id"], "name": source["name"], "dialect": source["dialect"]},
        "sql": out["sql"], "columns": out["columns"], "rows": out["rows"], "row_count": len(out["rows"]), "truncated": out["truncated"],
        "chart": _chart_public(plan), "accessibility": judge.accessibility_checks(plan),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def rechart(interaction_id: str, chart_type: str = "auto", hint: dict | None = None) -> dict:
    """Draw a stored answer's data as another chart type, without running the query again."""
    row = audit.get_row(interaction_id)
    if not row.get("result_columns"):
        raise BadRequest("That answer has no data to chart.")
    plan = charts.plan_chart(row["result_columns"], row["result_rows"] or [], row["question"], {**(hint or {}), "type": chart_type})
    return _chart_public(plan) | {"accessibility": judge.accessibility_checks(plan)}


# --- the built-in analyst ---------------------------------------------------------------------

def ask(ref: str, question: str, source_kind: str = "api", conversation_id: str = "") -> dict:
    """Question to SQL to chart to explanation.

    With an LLM set, it plans the query in a short loop and explains the result. Without one,
    it returns the tables that look relevant, so the data can still be explored.
    """
    started = time.monotonic()
    source = resolve(ref)
    question = str(question or "").strip()
    if not question:
        raise BadRequest("Enter a question.")
    if conversation_id:
        chats.check(source["id"], conversation_id)
    included = catalog.tables_of(source["id"], included_only=True)
    if not included:
        raise BadRequest("This data source has no tables switched on. Open Manage and refresh the catalog.")
    cfg = model_settings.load()
    brief = {"id": source["id"], "name": source["name"], "dialect": source["dialect"]}
    found = catalog.find(source, question, SHOWN_TABLES)
    base = {"data_source": brief, "question": question}

    if not model_settings.llm_enabled(cfg):
        result = {**base, "mode": "explore", "tables": found["tables"][:5], "joins": found["joins"], "elapsed_ms": _elapsed(started),
                  "narrative": "No LLM is set, so I can only point to the data. Set one on the Models page for me to write the query and draw the chart, or pick a table and use the chart builder."}
        return _finish(result, source, cfg, source_kind, conversation_id)

    tables = [catalog.public_table(row, source) for row in included]
    shown = tables if len(tables) <= SMALL_CATALOG else found["tables"]
    shown_ids = {t["id"] for t in shown}
    others = [t for t in tables if t["id"] not in shown_ids]
    history = chats.recent_context(conversation_id)

    def describe(names: list[str]) -> list[dict]:
        wanted = {name.strip().lower().replace('"', "").replace("`", "") for name in names}
        out = []
        for table in tables:
            labels = {table["table"].lower(), f"{table['schema']}.{table['table']}".lower()}
            if labels & wanted or any(label.split(".")[-1] in wanted for label in labels):
                out.append(table)
        return out

    try:
        agent = planner.run(
            cfg, source, question, shown, others, found["joins"], history,
            lambda sql, limit: _execute(source, sql, limit), describe, max(1, advanced.get("agent_steps")),
        )
    except BadRequest as exc:
        _record_failure(source, question, source_kind, conversation_id, str(exc), cfg)
        raise
    out = agent["result"]
    hint = dict(agent["chart"])
    plan = charts.plan_chart(out["columns"], out["rows"], question, hint)
    narrative = ""
    steps = list(agent["steps"])
    try:
        said = planner.interpret(cfg, question, agent["sql"], out, plan, agent["assumptions"])
        narrative = said["narrative"]
        if said["title"] and not str(hint.get("title") or "").strip():
            plan = charts.plan_chart(out["columns"], out["rows"], question, {**hint, "title": said["title"]})
        steps.append({"type": "interpret"})
    except Exception as exc:
        log.warning("Could not write the explanation: %s", exc)
        narrative = plan["description"]
        steps.append({"type": "interpret", "error": str(exc)[:200]})
    if agent["assumptions"]:
        narrative += "\n\nAssumptions: " + "; ".join(agent["assumptions"])

    result = {
        **base, "mode": "llm", "sql": out["sql"], "narrative": narrative, "assumptions": agent["assumptions"], "chart": _chart_public(plan),
        "columns": out["columns"], "rows": out["rows"], "row_count": len(out["rows"]), "truncated": out["truncated"],
        "steps": steps, "llm": {"provider": cfg["llm"]["provider"], "model": cfg["llm"]["model"]}, "elapsed_ms": _elapsed(started),
        "plan": plan,
    }
    return _finish(result, source, cfg, source_kind, conversation_id)


def _elapsed(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _finish(result: dict, source: dict, cfg: dict, source_kind: str, conversation_id: str) -> dict:
    """Write the audit record, attach it to a chat, and start the background review."""
    plan = result.pop("plan", None)
    review = None
    if plan is not None:
        review = {"checks": judge.accessibility_checks(plan), "llm": None, "status": "pending" if judge.enabled() else "none"}
    if source_kind == "ui" and not conversation_id:
        conversation_id = chats.start(source["id"], result["question"])
    result["conversation_id"] = conversation_id or None
    try:
        interaction_id = audit.record({
            "source": source_kind, "source_id": source["id"], "source_name": source["name"], "dialect": source["dialect"],
            "conversation_id": conversation_id, "question": result["question"], "mode": result["mode"], "sql": result.get("sql"),
            "narrative": result.get("narrative"), "chart_type": (result.get("chart") or {}).get("type"), "chart": result.get("chart"),
            "columns": result.get("columns"), "rows": result.get("rows"), "row_count": result.get("row_count"),
            "truncated": result.get("truncated"), "steps": result.get("steps"), "elapsed_ms": result.get("elapsed_ms"),
            "llm_provider": (result.get("llm") or {}).get("provider"), "llm_model": (result.get("llm") or {}).get("model"), "review": review,
        })
    except Exception:
        log.exception("Could not write the audit record")
        interaction_id = None
    result["interaction_id"] = interaction_id
    result["review"] = review
    result["reviewing"] = bool(review and review["status"] == "pending" and interaction_id)
    if conversation_id:
        chats.touch(conversation_id)
    if result["reviewing"]:
        judge.schedule(interaction_id)
    return result


def _record_failure(source: dict, question: str, source_kind: str, conversation_id: str, error: str, cfg: dict) -> None:
    try:
        audit.record({
            "source": source_kind, "source_id": source["id"], "source_name": source["name"], "dialect": source["dialect"],
            "conversation_id": conversation_id, "question": question, "mode": "error", "error": error,
            "llm_provider": cfg["llm"]["provider"], "llm_model": cfg["llm"]["model"],
        })
    except Exception:
        log.exception("Could not write the audit record")


# --- chart builder (no LLM) -------------------------------------------------------------------

_AGGREGATES = {"sum", "avg", "min", "max", "count", "count_distinct"}
_GRAINS = {"day", "week", "month", "quarter", "year"}


def build_query(ref: str, payload: dict) -> dict:
    """Write the SQL for 'measure by dimension' on one table, in the data source's dialect."""
    source = resolve(ref)
    row = catalog.get_table(source["id"], str(payload.get("table_id") or ""))
    columns = {c["name"] for c in row["columns"] or []}
    dialect = source["dialect"]
    dimension = str(payload.get("dimension") or "").strip()
    measure = str(payload.get("measure") or "").strip()
    aggregate = str(payload.get("aggregate") or "sum").lower()
    grain = str(payload.get("grain") or "").lower()
    if aggregate not in _AGGREGATES:
        raise BadRequest(f"aggregate must be one of: {', '.join(sorted(_AGGREGATES))}.")
    for label, name in (("dimension", dimension), ("measure", measure)):
        if name and name not in columns:
            raise BadRequest(f"The {label} {name!r} is not a column of {row['table_name']}.")
    if not dimension and not measure:
        raise BadRequest("Choose a dimension, a measure, or both.")
    if aggregate != "count" and not measure and dimension:
        aggregate = "count"
    table = warehouse.qualified_name(source, row["schema_name"], row["table_name"])
    parts, group = [], []
    ordering = ""
    if dimension:
        dim = dialects.quote(dimension, dialect)
        if grain:
            if grain not in _GRAINS:
                raise BadRequest(f"grain must be one of: {', '.join(sorted(_GRAINS))}.")
            dim_expr = _truncate(dialect, grain, dim)
            alias = f"{dimension}_{grain}"
        else:
            dim_expr, alias = dim, dimension
        parts.append(f"{dim_expr} AS {dialects.quote(alias, dialect)}")
        group.append("1")
        ordering = "1" if grain else "2 DESC"
    if aggregate == "count" and not measure:
        expr, alias = "COUNT(*)", "row_count"
    elif aggregate == "count_distinct":
        expr, alias = f"COUNT(DISTINCT {dialects.quote(measure, dialect)})", f"distinct_{measure}"
    else:
        expr, alias = f"{aggregate.upper()}({dialects.quote(measure, dialect)})", f"{aggregate}_{measure}"
    parts.append(f"{expr} AS {dialects.quote(alias, dialect)}")
    limit = max(1, min(int(payload.get("limit") or (500 if grain else 20)), max_rows()))
    sql = f"SELECT {', '.join(parts)}\nFROM {table}"
    if group:
        sql += f"\nGROUP BY {', '.join(group)}"
        sql += f"\nORDER BY {ordering}"
    sql += f"\nLIMIT {limit}"
    return {"sql": sql}


def _truncate(dialect: str, grain: str, column: str) -> str:
    if dialect == "impala":
        units = {"day": "DD", "month": "MONTH", "quarter": "Q", "year": "YEAR"}
        if grain not in units:
            raise BadRequest("Impala cannot group by week with the chart builder. Use day or month, or write the SQL.")
        return f"trunc({column}, '{units[grain]}')"
    return f"date_trunc('{grain}', {column})"
