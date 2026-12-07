"""The tools an agent can call. MCP and the in-app tester both run these exact functions.

An external LLM can use them to look at the data, write its own SQL, and have the
app draw the right chart. They do not need the built-in LLM; `ask_for_chart` is
the one tool that does, and it explains itself when none is set.
"""

import copy

from backend import audit, catalog, charts, judge, service, warehouse
from backend.errors import BadRequest

ROWS_IN_REPLY = 200  # rows returned to the agent; the chart still uses all of them


class Reply:
    """A tool result: JSON-friendly data, and optionally a PNG of the chart."""

    def __init__(self, data: dict, png: bytes | None = None):
        self.data = data
        self.png = png


def _trim_rows(rows: list[list]) -> tuple[list[list], bool]:
    return rows[:ROWS_IN_REPLY], len(rows) > ROWS_IN_REPLY


def _chart_reply(chart: dict, row_count: int) -> tuple[dict, bytes | None]:
    """The chart summary for an agent, and its PNG. Large data is left out of the spec to keep replies small."""
    spec = chart.get("spec")
    png = None
    if spec is not None:
        try:
            png = charts.render_png(spec)
        except Exception:  # an image is a convenience; the spec and rows are still returned
            png = None
        spec = copy.deepcopy(spec)
        values = (spec.get("data") or {}).get("values") or []
        if len(values) > 300:
            spec["data"] = {"values": values[:20], "note": f"{len(values)} rows in total; the first 20 are shown. Use the rows from run_query."}
    summary = {key: chart.get(key) for key in ("type", "title", "reason", "notes", "alternatives", "fields", "description")}
    summary["vega_lite_spec"] = spec
    summary["display"] = (
        "The chart is attached as a PNG image: show it to the user in your reply, and give the numbers as a short table only as "
        "well, never instead. For an interactive chart, draw vega_lite_spec in a canvas or any Vega-Lite renderer."
    )
    return summary, png


def list_data_sources(source: str = "mcp") -> Reply:
    return Reply({"data_sources": [
        {"id": s["id"], "name": s["name"], "description": s["description"], "dialect": s["dialect"], "kind": s["kind_label"],
         "tables": s["included_count"]}
        for s in service.list_data_sources()
    ]})


def describe_data_source(data_source: str, source: str = "mcp") -> Reply:
    return Reply(service.describe_data_source(data_source))


def find_data(data_source: str, question: str, limit: int = 6, source: str = "mcp") -> Reply:
    return Reply(service.find_data(data_source, question, limit))


def chart_data(
    data: str, chart_type: str = "auto", x: str = "", y: str = "", color: str = "", title: str = "", question: str = "", source: str = "mcp"
) -> Reply:
    """Draw data the caller already has (from the question or the conversation) as the chart that fits it. Uses no data source."""
    hint = {"type": chart_type or "auto", "x": x, "y": y, "color": color, "title": title}
    out = service.chart_data(data, hint, question, source)
    summary, png = _chart_reply(out["chart"], out["row_count"])
    rows, cut = _trim_rows(out["rows"])
    return Reply({
        "interaction_id": out["interaction_id"], "row_count": out["row_count"], "columns": out["columns"], "rows": rows[:50],
        "chart": summary, "accessibility": out["accessibility"],
    }, png)


def explore_table(data_source: str, table: str, column: str = "", rows: int = 10, source: str = "mcp") -> Reply:
    """Look at a table's rows, or at the common values and range of one column."""
    src = service.resolve(data_source)
    wanted = table.strip().lower().replace('"', "").replace("`", "")
    matches = [
        row for row in catalog.tables_of(src["id"], included_only=True)
        if wanted in (row["table_name"].lower(), f"{row['schema_name']}.{row['table_name']}".lower())
    ]
    if not matches:
        raise BadRequest(f"No switched-on table named {table!r}. Call describe_data_source to list them.")
    if len(matches) > 1:
        raise BadRequest(f"{table!r} exists in several schemas. Use schema.table.")
    if column:
        return Reply(service.column_values(src["id"], matches[0]["id"], column))
    preview = service.table_preview(src["id"], matches[0]["id"], rows)
    return Reply({"sql": preview["sql"], "columns": preview["columns"], "rows": preview["rows"]})


def run_query(data_source: str, sql: str, max_rows: int = 100, source: str = "mcp") -> Reply:
    """Run a read-only SELECT and get the rows, plus the chart that would fit them."""
    out = service.run_query(data_source, sql, max_rows)
    rows, cut = _trim_rows(out["rows"])
    chart = out["chart"]
    return Reply({
        "sql": out["sql"], "columns": out["columns"], "rows": rows, "row_count": out["row_count"], "truncated": out["truncated"],
        "rows_cut_for_reply": cut, "elapsed_ms": out["elapsed_ms"],
        "recommended_chart": {key: chart[key] for key in ("type", "reason", "alternatives", "fields", "description")},
    })


def render_chart(
    data_source: str, sql: str, chart_type: str = "auto", x: str = "", y: str = "", color: str = "", title: str = "",
    question: str = "", source: str = "mcp",
) -> Reply:
    """Run SQL and draw it as the chart that fits the data. chart_type is used only if it fits the data shape."""
    hint = {"type": chart_type or "auto", "x": x, "y": y, "color": color, "title": title}
    out = service.make_chart(data_source, sql, hint, question, source)
    summary, png = _chart_reply(out["chart"], out["row_count"])
    rows, cut = _trim_rows(out["rows"])
    return Reply({
        "interaction_id": out["interaction_id"], "sql": out["sql"], "row_count": out["row_count"], "truncated": out["truncated"],
        "columns": out["columns"], "rows": rows[:50], "chart": summary,
        "accessibility": out["accessibility"],
    }, png)


def ask_for_chart(data_source: str, question: str, csv: str = "", source: str = "mcp") -> Reply:
    """Let the built-in LLM write the query, draw the chart and explain it. `csv` is optional data to query with the source's tables."""
    out = service.ask(data_source, question, source, files=[{"name": "data.csv", "content": csv}] if csv.strip() else None)
    if out["mode"] != "llm":
        return Reply({
            "mode": out["mode"], "interaction_id": out.get("interaction_id"), "message": out["narrative"],
            "match": out.get("match"), "match_note": out.get("match_note"),
            "suggested_tables": [{"table": t.get("qualified") or t["table"], "columns": [c["name"] for c in t["columns"]], "score": t["score"]} for t in out["tables"]],
        })
    summary, png = _chart_reply(out["chart"], out["row_count"])
    rows, cut = _trim_rows(out["rows"])
    return Reply({
        "mode": "llm", "interaction_id": out["interaction_id"], "narrative": out["narrative"], "sql": out["sql"],
        "assumptions": out["assumptions"], "row_count": out["row_count"], "truncated": out["truncated"], "columns": out["columns"],
        "rows": rows[:50], "chart": summary, "accessibility": (out["review"] or {}).get("checks"),
        "review": "pending: call review_chart for the judge's verdict" if out["reviewing"] else "not requested",
    }, png)


def review_chart(interaction_id: str, source: str = "mcp") -> Reply:
    """Have the judge model check an answer's SQL, chart and wording. Needs a judge (or LLM) set in the app."""
    review = judge.review_now(interaction_id)
    return Reply({"interaction_id": interaction_id, "review": review})


def rate_chart(interaction_id: str, rating: str, reason: str = "", comment: str = "", source: str = "mcp") -> Reply:
    result = audit.rate(interaction_id, rating, reason, comment)
    return Reply({"interaction_id": interaction_id, "rating": result["rating"]})


# Described for the in-app tester. Names and parameters match the MCP tools.
CATALOG = [
    {"name": "list_data_sources", "description": "List the warehouse connections you can use (your own and public ones) and their SQL dialect.", "params": [], "fn": list_data_sources},
    {"name": "describe_data_source", "description": "Tables, columns, join keys and the SQL dialect rules for one data source. Read this before writing SQL.",
     "params": [{"name": "data_source", "type": "string", "required": True, "help": "Id or unique name"}], "fn": describe_data_source},
    {"name": "find_data", "description": "Find the tables and columns that look relevant to a question. The reply's match field says none, weak or good; on none or weak, do not chart the tables.",
     "params": [{"name": "data_source", "type": "string", "required": True}, {"name": "question", "type": "string", "required": True},
                {"name": "limit", "type": "integer", "default": 6}], "fn": find_data},
    {"name": "chart_data", "description": "Draw data you already have (CSV or JSON from the question or conversation) as the chart that fits it. No data source needed.",
     "params": [{"name": "data", "type": "text", "required": True, "help": "CSV with a header row, or JSON rows"},
                {"name": "chart_type", "type": "string", "default": "auto", "help": "auto, bar, grouped_bar, stacked_bar, line, area, scatter, donut, heatmap, histogram, kpi, table"},
                {"name": "x", "type": "string"}, {"name": "y", "type": "string"}, {"name": "color", "type": "string"},
                {"name": "title", "type": "string"}, {"name": "question", "type": "string", "help": "The question this answers; helps choose the chart"}], "fn": chart_data},
    {"name": "explore_table", "description": "Look at rows of a table, or the common values and range of one column.",
     "params": [{"name": "data_source", "type": "string", "required": True}, {"name": "table", "type": "string", "required": True, "help": "schema.table or table"},
                {"name": "column", "type": "string", "help": "Optional: a column to profile"}, {"name": "rows", "type": "integer", "default": 10}], "fn": explore_table},
    {"name": "run_query", "description": "Run a read-only SELECT in the source's dialect and get rows plus the recommended chart.",
     "params": [{"name": "data_source", "type": "string", "required": True}, {"name": "sql", "type": "text", "required": True},
                {"name": "max_rows", "type": "integer", "default": 100}], "fn": run_query},
    {"name": "render_chart", "description": "Run SQL and draw the chart that fits the data. Returns a PNG, the Vega-Lite spec and accessibility checks.",
     "params": [{"name": "data_source", "type": "string", "required": True}, {"name": "sql", "type": "text", "required": True},
                {"name": "chart_type", "type": "string", "default": "auto", "help": "auto, bar, grouped_bar, stacked_bar, line, area, scatter, donut, heatmap, histogram, kpi, table"},
                {"name": "x", "type": "string"}, {"name": "y", "type": "string"}, {"name": "color", "type": "string"},
                {"name": "title", "type": "string"}, {"name": "question", "type": "string", "help": "The question this answers; helps choose the chart"}], "fn": render_chart},
    {"name": "ask_for_chart", "description": "Ask in plain English. The app's LLM finds the data, writes the SQL, draws the chart and explains it.",
     "params": [{"name": "data_source", "type": "string", "required": True}, {"name": "question", "type": "text", "required": True}, {"name": "csv", "type": "text", "required": False}], "fn": ask_for_chart},
    {"name": "review_chart", "description": "Have the judge model check an answer's SQL, chart and wording.",
     "params": [{"name": "interaction_id", "type": "string", "required": True}], "fn": review_chart},
    {"name": "rate_chart", "description": "Record up or down feedback on an answer.",
     "params": [{"name": "interaction_id", "type": "string", "required": True}, {"name": "rating", "type": "string", "required": True, "help": "up, down or none"},
                {"name": "reason", "type": "string"}, {"name": "comment", "type": "string"}], "fn": rate_chart},
]
BY_NAME = {item["name"]: item for item in CATALOG}


def public_catalog() -> list[dict]:
    return [{key: item[key] for key in ("name", "description", "params")} for item in CATALOG]


def call(name: str, arguments: dict) -> Reply:
    """Run a tool by name with named arguments. Used by the in-app tester."""
    item = BY_NAME.get(name)
    if item is None:
        raise BadRequest(f"Unknown tool {name!r}.")
    known = {param["name"]: param for param in item["params"]}
    kwargs = {}
    for key, value in (arguments or {}).items():
        if key not in known:
            raise BadRequest(f"{name} has no argument {key!r}.")
        if value in (None, ""):
            continue
        kwargs[key] = int(value) if known[key]["type"] == "integer" else value
    missing = [p["name"] for p in item["params"] if p.get("required") and p["name"] not in kwargs]
    if missing:
        raise BadRequest(f"{name} needs: {', '.join(missing)}.")
    return item["fn"](**kwargs, source="mcp")
