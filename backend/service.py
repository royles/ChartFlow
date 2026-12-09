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

from backend import advanced, audit, catalog, chats, charts, coltypes, db, dialects, judge, live, model_settings, planner, schema_model, security, sql_guard, starters, stopping, uploads, warehouse
from backend.errors import BadRequest, Forbidden, NotFound
from backend.settings import max_rows, query_timeout

log = logging.getLogger("chartflow")

_NAMED_CHART = re.compile(
    r"\b(bar|column|line|area|pie|donut|doughnut|scatter|heat ?map|histogram|table|kpi|stacked|grouped)\b", re.I
)
SHOWN_TABLES = 8  # tables put in the prompt in full when the catalog is large
SMALL_CATALOG = 12  # at or below this many tables, all of them go in the prompt


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# --- data sources -----------------------------------------------------------------------------

def resolve(name_or_id: str) -> dict:
    """Find a data source the caller may use, by id or by a name unique among those.

    Sources the caller may not see are reported as missing, so their names stay private.
    """
    ref = str(name_or_id or "").strip()
    if ref and is_context(ref):
        raise BadRequest("The Scratchpad holds data you attach or paste, not tables. Ask it a question with the data attached, or pass csv.")
    visible, params = security.visible_sql()
    row = db.one(f"SELECT * FROM data_sources WHERE id = ? AND {visible}", (ref, *params))
    if row:
        return row
    matches = db.many(f"SELECT * FROM data_sources WHERE lower(name) = lower(?) AND {visible} ORDER BY created_at", (ref, *params))
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise NotFound(f"No data source named {ref!r}.")
    raise BadRequest(f"More than one data source is named {ref!r}. Use an id: {', '.join(m['id'] for m in matches)}")


def _counts(source_id: str) -> dict:
    row = db.one("SELECT COUNT(*) AS tables, COALESCE(SUM(included), 0) AS included FROM catalog_tables WHERE source_id = ?", (source_id,))
    return {"table_count": row["tables"], "included_count": int(row["included"])}


def _editable(ref: str) -> dict:
    """A data source the caller may change: their own, or any for an admin."""
    source = resolve(ref)
    if not security.owns(source["owner"]):
        raise Forbidden("Only the owner or an admin can change this data source.")
    return source


def _app_credentials(owner: str) -> bool:
    """CDW_PASSWORD, CDW_JWT and Cloudera AI data connections are the app's own sign-in, so only admins' sources use them."""
    return security.user_is_admin(owner)


def public_source(row: dict) -> dict:
    return {
        "id": row["id"], "name": row["name"], "description": row["description"], "kind": row["kind"], "dialect": row["dialect"],
        "kind_label": warehouse.KINDS[row["kind"]]["label"], "config": row["config"] or {}, "refreshed_at": row["refreshed_at"],
        "created_at": row["created_at"], "owner": row["owner"], "visibility": row["visibility"], "can_edit": security.owns(row["owner"]),
        "app_credentials": _app_credentials(row["owner"]),
        **warehouse.secrets_status(row["id"], _app_credentials(row["owner"])), **_counts(row["id"]),
    }


def scratchpad_public() -> dict:
    return {
        "id": SCRATCHPAD["id"], "name": SCRATCHPAD["name"], "description": SCRATCHPAD["description"], "kind": "scratchpad",
        "dialect": "duckdb", "kind_label": "Temporary, for attached data", "config": {}, "refreshed_at": None, "created_at": "",
        "owner": "", "visibility": "private", "can_edit": False, "app_credentials": False, "table_count": 0, "included_count": 0,
        "scratchpad": True,
    }


def list_data_sources() -> list[dict]:
    """The caller's own data sources and the public ones (every one for an admin), then the Scratchpad."""
    visible, params = security.visible_sql()
    rows = [public_source(row) for row in db.many(f"SELECT * FROM data_sources WHERE {visible} ORDER BY created_at", params)]
    return [*rows, scratchpad_public()]


def get_data_source(ref: str) -> dict:
    if str(ref or "").strip() and is_context(ref):
        return scratchpad_public()
    return public_source(resolve(ref))


def chat_scope(ref: str) -> str:
    """The id chats are kept under: a data source's, or the Scratchpad's."""
    return SCRATCHPAD["id"] if is_context(ref) else resolve(ref)["id"]


def _name(value) -> str:
    name = str(value or "").strip()
    if not name:
        raise BadRequest("A data source needs a name.")
    if is_context(name):
        raise BadRequest(f"{SCRATCHPAD['name']} is the built-in place for attached data. Choose another name.")
    if len(name) > 80:
        raise BadRequest("Name must be 80 characters or fewer.")
    return name


def _check_connection(config: dict, owner: str) -> None:
    if config.get("data_connection") and not _app_credentials(owner):
        raise Forbidden("Only an admin's data sources can use a Cloudera AI data connection, because it signs in as the app.")


def create_data_source(payload: dict, owner: str = "", visibility: str = "") -> dict:
    kind = str(payload.get("kind") or "")
    config = warehouse.check_config(kind, payload.get("config") or {})
    name = _name(payload.get("name"))
    owner = owner or security.new_owner()
    if db.one("SELECT id FROM data_sources WHERE lower(name) = lower(?) AND owner = ?", (name, owner)):
        raise BadRequest(f"You already have a data source named {name!r}.")
    description = str(payload.get("description") or "").strip()
    if len(description) > 500:
        raise BadRequest("Description must be 500 characters or fewer.")
    _check_connection(config, owner)
    source_id = str(uuid.uuid4())
    db.insert("data_sources", {
        "id": source_id, "name": name, "description": description, "kind": kind, "dialect": warehouse.KINDS[kind]["dialect"],
        "config": config, "refreshed_at": None, "created_at": _now(), "owner": owner,
        "visibility": visibility or security.check_visibility(payload.get("visibility")),
    })
    warehouse.set_secrets(source_id, payload.get("secrets") or {})
    return public_source(resolve(source_id))


def update_data_source(ref: str, payload: dict) -> dict:
    current = _editable(ref)
    fields: dict = {}
    if "owner" in payload and payload.get("owner") != current["owner"]:
        fields["owner"] = security.check_new_owner(payload.get("owner"))
    owner = fields.get("owner", current["owner"])
    if "visibility" in payload:
        fields["visibility"] = security.check_visibility(payload.get("visibility"), current["visibility"])
    if "name" in payload or "owner" in fields:
        name = _name(payload.get("name", current["name"]))
        clash = db.one("SELECT id FROM data_sources WHERE lower(name) = lower(?) AND owner = ? AND id != ?", (name, owner, current["id"]))
        if clash:
            raise BadRequest(f"{owner} already has a data source named {name!r}.")
        fields["name"] = name
    if "description" in payload:
        description = str(payload.get("description") or "").strip()
        if len(description) > 500:
            raise BadRequest("Description must be 500 characters or fewer.")
        fields["description"] = description
    if "config" in payload and current["kind"] != "sample":
        fields["config"] = warehouse.check_config(current["kind"], payload["config"] or {})
    _check_connection(fields.get("config", current["config"] or {}), owner)
    _update_owned(current["id"], fields)
    if "secrets" in payload or "clear" in payload:
        warehouse.set_secrets(current["id"], payload.get("secrets") or {}, payload.get("clear") or [])
    if "owner" in fields:
        warehouse.forget_engines(current["id"])
    return public_source(resolve(current["id"]))


def _update_owned(source_id: str, fields: dict) -> None:
    """Change a data source row, only where the caller may: the store checks ownership too."""
    if not fields:
        return
    keys = list(fields)
    cells = [db.dumps(fields[key]) if key == "config" else fields[key] for key in keys]
    owned, params = security.owned_sql()
    changed = db.execute(
        f"UPDATE data_sources SET {', '.join(f'{key} = ?' for key in keys)} WHERE id = ? AND {owned}", (*cells, source_id, *params)
    )
    if not changed:
        raise Forbidden("Only the owner or an admin can change this data source.")


def delete_data_source(ref: str) -> None:
    current = _editable(ref)
    owned, params = security.owned_sql()
    if not db.execute(f"DELETE FROM data_sources WHERE id = ? AND {owned}", (current["id"], *params)):
        raise Forbidden("Only the owner or an admin can delete this data source.")
    db.execute("DELETE FROM conversations WHERE source_id = ?", (current["id"],))
    warehouse.forget(current["id"])


def _form(payload: dict, browsing: bool = False) -> tuple[str, dict, dict, bool]:
    """A connection form's kind, checked config, secrets and whether the app's own credentials may be used."""
    kind = str(payload.get("kind") or "")
    config = warehouse.check_config(kind, payload.get("config") or {}, browsing)
    secrets = {}
    owner = security.new_owner()
    ref = str(payload.get("id") or "")
    if ref:
        saved = _editable(ref)
        owner = saved["owner"]
        secrets = warehouse.get_secrets(saved["id"])
    _check_connection(config, owner)
    for key in ("password", "token"):
        if str(payload.get("secrets", {}).get(key) or "").strip():
            secrets[key] = str(payload["secrets"][key]).strip()
    return kind, config, secrets, _app_credentials(owner)


def test_connection(payload: dict) -> dict:
    """Try a connection form before saving. A saved source's secrets are used when the form leaves them blank."""
    return warehouse.test(*_form(payload))


def connection_choices(payload: dict) -> dict:
    """The catalogs or schemas a connection form could pick, read with the form's own details."""
    what = "catalogs" if payload.get("what") == "catalogs" else "schemas"
    return warehouse.choices(*_form(payload, browsing=what == "catalogs"), what=what)


def parse_jdbc_url(payload: dict) -> dict:
    return warehouse.parse_jdbc(payload.get("url"))


def ensure_sample() -> None:
    """The bundled sample warehouse is always available as a data source."""
    if db.one("SELECT id FROM data_sources WHERE kind = 'sample'"):
        return
    source = create_data_source({
        "name": "Sample retail", "kind": "sample", "config": {},
        "description": "Made-up retail sales (orders, products, stores, customers) in DuckDB. Try the app here before connecting a warehouse.",
    }, owner=security.admin_name(), visibility=security.PUBLIC)
    catalog.refresh(resolve(source["id"]))


def starter_questions(ref: str, remake: bool = False) -> dict:
    """Suggested first questions for the chat. Made when the catalog is read; remade on request by the owner."""
    source = _editable(ref) if remake else resolve(ref)
    if remake or (not (source.get("starters") or {}).get("questions") and source["kind"] != "sample" and _counts(source["id"])["included_count"]):
        starters.schedule(source["id"])
    return starters.get(source)


def refresh_catalog(ref: str, progress_id: str = "") -> dict:
    source = _editable(ref)
    catalog.refresh(source, progress_id)
    return get_data_source(source["id"])


# --- tables and exploring ---------------------------------------------------------------------

def list_tables(ref: str) -> list[dict]:
    source = resolve(ref)
    return [catalog.public_table(row, source) for row in catalog.tables_of(source["id"])]


def schema_view(ref: str) -> dict:
    """The inferred schema model: links between tables, and bronze, silver and gold layers, kept with the data source."""
    source = resolve(ref)
    return schema_model.view(source["id"])


def infer_schema(ref: str) -> dict:
    source = _editable(ref)
    schema_model.rebuild(source["id"])
    return schema_model.view(source["id"])


def set_schema_link(ref: str, link_id: str, status: str) -> dict:
    source = _editable(ref)
    return schema_model.set_link(source["id"], link_id, status)


def set_table_layer(ref: str, table_id: str, layer: str) -> dict:
    source = _editable(ref)
    return schema_model.set_layer(source["id"], table_id, layer)


def update_table(ref: str, table_id: str, payload: dict) -> dict:
    source = _editable(ref)
    row = catalog.get_table(source["id"], table_id)
    fields: dict = {}
    if "included" in payload:
        fields["included"] = 1 if payload["included"] else 0
    if "description" in payload:
        description = str(payload.get("description") or "").strip()
        if len(description) > 500:
            raise BadRequest("Description must be 500 characters or fewer.")
        fields["description"] = description
    _update_tables(source["id"], fields, "id = ?", (row["id"],))
    return catalog.public_table(catalog.get_table(source["id"], table_id), source)


def set_all_tables(ref: str, included: bool) -> list[dict]:
    source = _editable(ref)
    _update_tables(source["id"], {"included": 1 if included else 0})
    return list_tables(source["id"])


def _update_tables(source_id: str, fields: dict, where: str = "1 = 1", params: tuple = ()) -> None:
    """Change catalog rows of a data source, only where the caller owns the source."""
    if not fields:
        return
    owned, owner_params = security.owned_sql()
    db.execute(
        f"UPDATE catalog_tables SET {', '.join(f'{key} = ?' for key in fields)} "
        f"WHERE source_id = ? AND {where} AND source_id IN (SELECT id FROM data_sources WHERE {owned})",
        (*fields.values(), source_id, *params, *owner_params),
    )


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
    tables = schema_model.annotate([catalog.public_table(row, source) for row in catalog.tables_of(source["id"], included_only=True)], source["id"])
    names = {f"{t['schema']}.{t['table']}" if t["schema"] else t["table"] for t in tables}
    return {
        "data_source": {"id": source["id"], "name": source["name"], "description": source["description"], "dialect": source["dialect"]},
        "dialect_rules": dialects.rules_text(source["dialect"]),
        "tables": tables,
        "joins": catalog._joins(tables),
        "relationships": schema_model.public_links(source["id"], names),
        "schema_note": "Layers (bronze, silver, gold), roles (fact, dimension) and relationships are inferred from names and types. "
                       "Relationships marked confirmed:false are likely, not certain; check the columns before joining.",
        "limits": {"max_rows": max_rows(), "query_timeout_seconds": query_timeout()},
    }


def find_data(ref: str, question: str, limit: int = 6) -> dict:
    source = resolve(ref)
    found = catalog.find(source, question, limit)
    return {"data_source": {"id": source["id"], "name": source["name"], "dialect": source["dialect"]}, **found}


# --- queries and charts -----------------------------------------------------------------------

SCRATCHPAD = {
    "id": "scratchpad", "name": "Scratchpad", "dialect": "duckdb", "kind": "context", "config": {}, "owner": "",
    "description": "A temporary place for data you attach or paste. It belongs to the chat that supplied it and is not part of any data source.",
}
CONTEXT_TEXT = "Data provided in the request (passed in the context or the prompt), not read from any data source."


def is_context(ref) -> bool:
    """No data source named, or the Scratchpad named."""
    text = str(ref or "").strip().lower()
    return not text or text in (SCRATCHPAD["id"], SCRATCHPAD["name"].lower())


def _sid(source: dict) -> str | None:
    """The data source id to record: none for the Scratchpad, which is not a data source."""
    return None if source.get("kind") == "context" else source["id"]


def data_origin(source: dict, staged: list[dict], from_context: bool, from_source: bool) -> dict:
    """Where the data in an answer came from, in words that name no internal data source when it came with the request."""
    tables = [row["table_name"] for row in staged or []]
    if source.get("kind") == "context" or (from_context and not from_source):
        return {"kind": "context", "text": CONTEXT_TEXT, "tables": tables}
    if from_context:
        return {"kind": "data_source_and_context", "data_source": source["name"], "tables": tables,
                "text": f"Data from the data source {source['name']!r} combined with data provided in the request (context or prompt)."}
    return {"kind": "data_source", "data_source": source["name"], "text": f"Data from the data source {source['name']!r}."}


def _no_warehouse(_sql: str):
    raise BadRequest("Data provided in the request is analysed on its own: write the query over the uploaded table only.")


def _execute(source: dict, sql: str, limit: int = 0, staged: list[dict] | None = None) -> dict:
    """Guard and run one query. `limit` 0 means the configured row cap. `staged` are the uploads the query may read."""
    cap = min(limit, max_rows()) if limit else max_rows()
    allowed = [
        {"schema_name": r["schema_name"], "table_name": r["table_name"], "columns": r["columns"] or []}
        for r in catalog.tables_of(source["id"], included_only=True)
    ] + uploads.allowed(staged or [])
    config = source["config"] or {}
    checked = sql_guard.check(
        sql, source["dialect"], allowed, warehouse.default_schema(source["kind"], config), str(config.get("catalog") or ""), cap
    )
    names = {row["table_name"] for row in staged or []}
    mine = [not schema and name in names for schema, name in checked.tables]
    if any(mine):
        remote = _no_warehouse if source.get("kind") == "context" else (lambda text: warehouse.run(source, text, cap, query_timeout()))
        out = uploads.run(source, checked, staged, cap, query_timeout(), remote)
    else:
        out = _run_leniently(source, checked.sql, cap)
    out["sql"] = checked.sql
    out["from_context"], out["from_source"] = any(mine), not all(mine)
    return out


def _run_leniently(source: dict, sql: str, cap: int) -> dict:
    """Run the query. If one unreadable value in a text column stops it, run it again so such values become blank."""
    try:
        return warehouse.run(source, sql, cap, query_timeout())
    except BadRequest as exc:
        softer = sql_guard.lenient(sql, source["dialect"]) if sql_guard.is_parse_failure(str(exc)) else sql
        if softer == sql:
            raise
    out = warehouse.run(source, softer, cap, query_timeout())
    out["lenient"] = True
    return out


def _chart_public(plan: dict) -> dict:
    return {key: plan.get(key) for key in ("type", "reason", "notes", "alternatives", "fields", "title", "description", "profile", "spec", "options", "axes", "can", "forecast")}


def run_query(ref: str, sql: str, max_rows_: int = 0) -> dict:
    """Run guarded SQL. The answer includes the rows and the chart that fits them."""
    source = resolve(ref)
    started = time.monotonic()
    out = _execute(source, sql, int(max_rows_ or 0))
    plan = charts.plan_chart(out["columns"], out["rows"], "")
    out["rows"] = charts.sort_rows(plan, out["columns"], out["rows"])
    return {
        "data_source": {"id": source["id"], "name": source["name"], "dialect": source["dialect"]},
        "sql": out["sql"], "columns": out["columns"], "rows": out["rows"], "row_count": len(out["rows"]),
        "truncated": out["truncated"], "elapsed_ms": int((time.monotonic() - started) * 1000), "chart": _chart_public(plan),
    }


def make_chart(ref: str, sql: str, hint: dict | None = None, question: str = "", source_kind: str = "api", files: list | None = None) -> dict:
    """Run SQL and draw it as the chart that fits the data, or the type asked for if it fits.

    Data sent with the request (`files`, CSV text) always goes to the Scratchpad: it is analysed on its own, whatever data source
    is named, and the answer names no data source.
    """
    supplied = any(str(item.get("content") or "").strip() for item in files or [] if isinstance(item, dict))
    context = supplied or is_context(ref)
    if context and not supplied:
        raise BadRequest("Name a data source, or pass the data with the request as csv.")
    source = SCRATCHPAD if context else resolve(ref)
    started = time.monotonic()
    _, staged = _with_uploads(question or "chart", "", None, files, isolated=True) if files else (question, [])
    try:
        out = _execute(source, sql, 0, staged)
    finally:
        uploads.discard(staged)
    origin = data_origin(source, staged, out.pop("from_context", False), out.pop("from_source", False))
    plan = charts.plan_chart(out["columns"], out["rows"], question, hint or {})
    out["rows"] = charts.sort_rows(plan, out["columns"], out["rows"])
    interaction_id = audit.record({
        "source": source_kind, "source_id": _sid(source), "source_name": source["name"], "dialect": source["dialect"],
        "question": question or f"Chart of: {out['sql'][:200]}", "mode": "chart", "sql": out["sql"], "chart_type": plan["type"],
        "chart": _chart_public(plan), "columns": out["columns"], "rows": out["rows"], "row_count": len(out["rows"]),
        "truncated": out["truncated"], "elapsed_ms": int((time.monotonic() - started) * 1000),
        "review": {"checks": judge.accessibility_checks(plan), "llm": None, "status": "none"},
    })
    return {
        "interaction_id": interaction_id, "data_origin": origin,
        "data_source": None if origin["kind"] == "context" else {"id": source["id"], "name": source["name"], "dialect": source["dialect"]},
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

def ask(
    ref: str, question: str, source_kind: str = "api", conversation_id: str = "", upload_ids: list | None = None, files: list | None = None
) -> dict:
    """Question to SQL to chart to explanation. Data sent with an MCP request, or with no data source, is used once and not kept."""
    single_use: list[dict] = []
    try:
        return _ask(ref, question, source_kind, conversation_id, upload_ids, files, single_use)
    finally:
        uploads.discard(single_use)


def _ask(ref: str, question: str, source_kind: str, conversation_id: str, upload_ids: list | None, files: list | None, single_use: list) -> dict:
    """The work of `ask`.

    With an LLM set, it plans the query in a short loop and explains the result. Without one,
    it returns the tables that look relevant, so the data can still be explored.
    """
    started = time.monotonic()
    home = SCRATCHPAD if is_context(ref) else resolve(ref)
    source = home
    question = str(question or "").strip()
    if not question:
        raise BadRequest("Enter a question.")
    if conversation_id:
        chats.check(home["id"], conversation_id)
    once = source_kind != "ui" and not conversation_id
    question, staged = _with_uploads(question, conversation_id, upload_ids, files, isolated=once)
    if once:
        single_use.extend(staged)
    if staged:
        source = SCRATCHPAD
    context = source is SCRATCHPAD
    if context and not staged:
        raise BadRequest("The Scratchpad needs data: attach a CSV, paste a table into the question, or pass csv.")
    included = [] if context else catalog.tables_of(source["id"], included_only=True)
    if not included and not staged:
        raise BadRequest("This data source has no tables switched on. Open Manage and refresh the catalog.")
    cfg = model_settings.load()
    brief = None if context else {"id": source["id"], "name": source["name"], "dialect": source["dialect"]}
    found = {"tables": [], "joins": []} if context else catalog.find(source, question, SHOWN_TABLES)
    base = {"data_source": brief, "question": question, "uploads": [uploads.public(row) for row in staged],
            "data_origin": data_origin(source, staged, bool(staged), not context)}

    if not model_settings.llm_enabled(cfg):
        result = {**base, "mode": "explore", "tables": found["tables"][:5], "joins": found["joins"], "elapsed_ms": _elapsed(started),
                  "narrative": ("No LLM is set, so I can only point to the data. Set one on the Models page for me to write the query and draw the chart, or pick a table and use the chart builder."
                                if not context else "No LLM is set, so I cannot write the query. Write SQL over the provided table and chart it with render_chart.")}
        if staged and not once:
            result["narrative"] += " Your upload is kept for this chat as " + ", ".join(row["table_name"] for row in staged) + "."
        return _finish(result, source, cfg, source_kind, conversation_id, staged, home["id"])

    live.phase("finding", "Finding the tables that fit the question" if not context else "Reading the data you provided")
    tables = [] if context else schema_model.annotate([catalog.public_table(row, source) for row in included], source["id"])
    if not context:
        schema_model.annotate(found["tables"], source["id"])
    shown = uploads.as_tables(staged, alone=context) + (tables if len(tables) <= SMALL_CATALOG else found["tables"])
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
            lambda sql, limit: _execute(source, sql, limit, staged), describe, max(1, advanced.get("agent_steps")),
        )
    except BadRequest as exc:
        stopping.check()
        _record_failure(source, question, source_kind, conversation_id, str(exc), cfg)
        raise
    stopping.check()
    out = agent["result"]
    if out.pop("lenient", False):
        agent["assumptions"] = [*agent["assumptions"], "Some values could not be read as dates or numbers, so they are left blank rather than stopping the query."]
    hint = dict(agent["chart"])
    for key, unset in (("forecast", (0, "0", None, "", False)), ("error_bars", ("off", None, "", False))):
        if hint.get(key) in unset:
            hint.pop(key, None)  # the wording of the question decides
    if not _NAMED_CHART.search(question):
        hint.pop("type", None)  # the first chart follows best practice for the data unless the person named a type
    elif charts.normalize_type(hint.get("type")) in ("", "auto", None):
        hint["type"] = charts.named_type(question) or hint.get("type")
    live.phase("drawing", f"Choosing a chart for {len(out['rows']):,} rows")
    plan = charts.plan_chart(out["columns"], out["rows"], question, hint)
    out["rows"] = charts.sort_rows(plan, out["columns"], out["rows"])
    chart_step = {"type": "chart", "chart_type": plan.get("type"), "title": plan.get("title") or ""}
    live.step(chart_step)
    narrative = ""
    steps = [*agent["steps"], chart_step]
    origin = data_origin(source, staged, out.get("from_context", bool(staged)), out.get("from_source", not context))
    live.phase("explaining", f"{cfg['llm']['model']} is writing the explanation")
    try:
        said = planner.interpret(cfg, question, agent["sql"], out, plan, agent["assumptions"], context=origin["kind"] == "context")
        narrative = said["narrative"]
        if said["title"] and not str(hint.get("title") or "").strip():
            plan = charts.plan_chart(out["columns"], out["rows"], question, {**hint, "title": said["title"]})
        steps.append({"type": "interpret"})
    except Exception as exc:
        log.warning("Could not write the explanation: %s", exc)
        narrative = plan["description"]
        steps.append({"type": "interpret", "error": str(exc)[:200]})
    live.step(steps[-1])
    stopping.check()
    if agent["assumptions"]:
        narrative += "\n\nAssumptions: " + "; ".join(agent["assumptions"])

    result = {
        **base, "mode": "llm", "sql": out["sql"], "narrative": narrative, "assumptions": agent["assumptions"], "chart": _chart_public(plan),
        "columns": out["columns"], "rows": out["rows"], "row_count": len(out["rows"]), "truncated": out["truncated"],
        "steps": steps, "llm": {"provider": cfg["llm"]["provider"], "model": cfg["llm"]["model"]}, "elapsed_ms": _elapsed(started),
        "plan": plan,
    }
    result["data_origin"] = origin
    if origin["kind"] == "context":
        result["data_source"] = None
    return _finish(result, source, cfg, source_kind, conversation_id, staged, home["id"])


def _with_uploads(
    question: str, conversation_id: str, upload_ids: list | None, files: list | None, isolated: bool = False
) -> tuple[str, list[dict]]:
    """Stage any table pasted into the question or sent as files, and gather everything the chat may query.

    Tables are named after this chat's data and this request's only (`isolated` drops the chat's too), so another chat's uploads
    never change what the data is called.
    """
    ids = list(upload_ids or [])
    names: list[str] = [] if isolated else uploads.names_for(conversation_id, ids)

    def stage(content: str, label: str) -> None:
        row = uploads.stage(content, label, conversation_id, tuple(names))
        names.append(row["table"])
        ids.append(row["id"])

    for item in files or []:
        if isinstance(item, dict) and str(item.get("content") or "").strip():
            stage(str(item["content"]), str(item.get("name") or ""))
    words, pasted = uploads.extract(question)
    if pasted:
        stage(pasted, "")
        question = words
    staged = uploads.resolve(conversation_id, ids)
    if conversation_id:
        uploads.attach(staged, conversation_id)
    if not question.strip() and staged:
        question = "Chart this data and tell me what stands out."
    return question, staged


def _elapsed(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _finish(
    result: dict, source: dict, cfg: dict, source_kind: str, conversation_id: str, staged: list[dict] | None = None, home_id: str = ""
) -> dict:
    """Write the audit record, attach it to a chat, and start the background review."""
    plan = result.pop("plan", None)
    review = None
    if plan is not None:
        review = {"checks": judge.accessibility_checks(plan), "llm": None, "status": "pending" if judge.enabled() else "none"}
    if source_kind == "ui" and not conversation_id:
        conversation_id = chats.start(home_id or source["id"], result["question"])
    result["conversation_id"] = conversation_id or None
    if conversation_id and staged:
        uploads.attach(staged, conversation_id)
    try:
        interaction_id = audit.record({
            "source": source_kind, "source_id": _sid(source), "source_name": source["name"], "dialect": source["dialect"],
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
            "source": source_kind, "source_id": _sid(source), "source_name": source["name"], "dialect": source["dialect"],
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
    kinds = {c["name"]: coltypes.kind_of(c.get("type")) for c in row["columns"] or []}
    columns = set(kinds)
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
    _check_measure_type(aggregate, measure, kinds)
    if grain and dimension and kinds.get(dimension) != "temporal":
        raise BadRequest(f"A date grain needs a date or time column, but {dimension!r} is {kinds.get(dimension)}.")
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


_MEASURE_KINDS = {
    "sum": ("numeric",),
    "avg": ("numeric",),
    "min": ("numeric", "temporal"),
    "max": ("numeric", "temporal"),
}


def _check_measure_type(aggregate: str, measure: str, kinds: dict) -> None:
    """Sum and average need numbers; smallest and largest also work on dates. Counting works on anything."""
    allowed = _MEASURE_KINDS.get(aggregate)
    if not measure or allowed is None:
        return
    if kinds.get(measure) not in allowed:
        raise BadRequest(
            f"{aggregate.upper()} needs a {' or '.join(allowed)} column, but {measure!r} is {kinds.get(measure)}. "
            "Pick another column, or count the rows instead."
        )


def _truncate(dialect: str, grain: str, column: str) -> str:
    if dialect == "impala":
        units = {"day": "DD", "month": "MONTH", "quarter": "Q", "year": "YEAR"}
        if grain not in units:
            raise BadRequest("Impala cannot group by week with the chart builder. Use day or month, or write the SQL.")
        return f"trunc({column}, '{units[grain]}')"
    return f"date_trunc('{grain}', {column})"
