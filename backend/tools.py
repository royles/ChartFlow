"""The tools an agent can call. MCP and the in-app tester both run these exact functions.

An external LLM can use them to look at the data, write its own SQL, and have the
app draw the right chart. They do not need the built-in LLM; `ask_for_chart` is
the one tool that does, and it explains itself when none is set.
"""

import copy

from backend import audit, catalog, charts, dashboards, judge, service, warehouse
from backend.errors import BadRequest

ROWS_IN_REPLY = 200  # rows returned to the agent; the chart still uses all of them


class Reply:
    """A tool result: JSON-friendly data, and optionally the chart, with its PNG drawn only when asked for."""

    def __init__(self, data: dict, png: bytes | None = None, chart: dict | None = None, dashboard: dict | None = None):
        self.data = data
        self.chart = chart
        self.dashboard = dashboard
        self._png = png
        self._drawn = png is not None or chart is None

    @property
    def png(self) -> bytes | None:
        if not self._drawn:
            self._drawn = True
            try:
                self._png = charts.render_png(self.chart["spec"]) if self.chart.get("spec") is not None else None
            except Exception:  # an image is a convenience; the spec and rows are still returned
                self._png = None
        return self._png


def _trim_rows(rows: list[list]) -> tuple[list[list], bool]:
    return rows[:ROWS_IN_REPLY], len(rows) > ROWS_IN_REPLY


def _chart_reply(chart: dict, row_count: int) -> dict:
    """The chart summary for an agent. Large data is left out of the spec to keep replies small."""
    spec = chart.get("spec")
    if spec is not None:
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
    return summary


INTERACTIVE_NOTE = (
    "The user is already shown this chart as an interactive chart, so do not draw it again or link to an image of it. "
    "Refer to it in your reply and give the key numbers in words or a short table."
)


def app_chart(chart: dict) -> dict:
    """What the interactive chart view needs: the full spec and the words around it."""
    return {key: chart.get(key) for key in ("type", "title", "description", "notes", "spec")}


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


def _with_origin(chart: dict, origin: dict) -> dict:
    """Data that came with the request says so beside the chart. A data source's name is not repeated there."""
    if origin["kind"] == "data_source":
        return chart
    return {**chart, "notes": [*(chart.get("notes") or []), origin["text"]]}


def render_chart(
    data_source: str = "", sql: str = "", chart_type: str = "auto", x: str = "", y: str = "", color: str = "", title: str = "",
    question: str = "", source: str = "mcp", sort_x: str = "auto", sort_y: str = "auto", error_bars: str = "off", forecast: str = "0",
    csv: str = "",
) -> Reply:
    """Run SQL and draw it as the chart that fits the data. chart_type is used only if it fits the data shape.

    With `csv`, the data passed with the request goes to the Scratchpad and is the only data: the reply names no data source.
    """
    if not str(sql or "").strip():
        raise BadRequest("Pass the SELECT to run as sql.")
    hint = {"type": chart_type or "auto", "x": x, "y": y, "color": color, "title": title,
            "sort_x": sort_x, "sort_y": sort_y, "error_bars": error_bars, "forecast": forecast}
    out = service.make_chart(data_source, sql, hint, question, source, files=[{"name": "data.csv", "content": csv}] if csv.strip() else None)
    chart = _with_origin(out["chart"], out["data_origin"])
    summary = _chart_reply(chart, out["row_count"])
    rows, cut = _trim_rows(out["rows"])
    return Reply({
        "interaction_id": out["interaction_id"], "data_origin": out["data_origin"], "sql": out["sql"], "row_count": out["row_count"],
        "truncated": out["truncated"], "columns": out["columns"], "rows": rows[:50], "chart": summary,
        "accessibility": out["accessibility"],
    }, chart=chart)


def ask_for_chart(data_source: str = "", question: str = "", csv: str = "", source: str = "mcp") -> Reply:
    """Let the built-in LLM write the query, draw the chart and explain it. `csv` is optional data for the Scratchpad.

    With `csv`, the data passed with the request goes to the Scratchpad and is the only data: the reply names no data source.
    """
    out = service.ask(data_source, question, source, files=[{"name": "data.csv", "content": csv}] if csv.strip() else None)
    if out["mode"] != "llm":
        return Reply({
            "mode": out["mode"], "interaction_id": out.get("interaction_id"), "data_origin": out["data_origin"], "message": out["narrative"],
            "suggested_tables": [{"table": t.get("qualified") or t["table"], "columns": [c["name"] for c in t["columns"]], "score": t["score"]} for t in out["tables"]],
        })
    chart = _with_origin(out["chart"], out["data_origin"])
    summary = _chart_reply(chart, out["row_count"])
    rows, cut = _trim_rows(out["rows"])
    return Reply({
        "mode": "llm", "interaction_id": out["interaction_id"], "data_origin": out["data_origin"], "narrative": out["narrative"], "sql": out["sql"],
        "assumptions": out["assumptions"], "row_count": out["row_count"], "truncated": out["truncated"], "columns": out["columns"],
        "rows": rows[:50], "chart": summary, "accessibility": (out["review"] or {}).get("checks"),
        "review": "pending: call review_chart for the judge's verdict" if out["reviewing"] else "not requested",
    }, chart=chart)


def review_chart(interaction_id: str, source: str = "mcp") -> Reply:
    """Have the judge model check an answer's SQL, chart and wording. Needs a judge (or LLM) set in the app."""
    review = judge.review_now(interaction_id)
    return Reply({"interaction_id": interaction_id, "review": review})


def rate_chart(interaction_id: str, rating: str, reason: str = "", comment: str = "", source: str = "mcp") -> Reply:
    result = audit.rate(interaction_id, rating, reason, comment)
    return Reply({"interaction_id": interaction_id, "rating": result["rating"]})


def _board_summary(board: dict) -> dict:
    return {
        "dashboard_id": board["id"], "title": board["title"], "description": board["description"], "refreshed_at": board.get("refreshed_at"),
        "charts": [
            {"tile_id": tile["id"], "position": tile["position"], "title": tile["title"], "width": _WIDTH_NAMES.get(tile["width"], tile["width"]),
             "height": tile["height"], "chart_type": (tile["chart"] or {}).get("type"), "question": tile["question"],
             "interaction_id": tile["interaction_id"], "error": tile["error"]}
            for tile in board["tiles"]
        ],
    }


_WIDTH_NAMES = {value: key for key, value in dashboards.WIDTHS.items()}


def list_dashboards(source: str = "mcp") -> Reply:
    return Reply({"dashboards": [
        {"dashboard_id": d["id"], "title": d["title"], "description": d["description"], "charts": d["tiles"], "updated_at": d["updated_at"]}
        for d in dashboards.list_mine()
    ]})


def create_dashboard(title: str, description: str = "", source: str = "mcp") -> Reply:
    return Reply(_board_summary(dashboards.create(title, description)))


def edit_dashboard(dashboard: str, title: str = "", description: str = "", clear_description: bool = False, source: str = "mcp") -> Reply:
    """Change a dashboard's title and/or description."""
    board = dashboards.resolve(dashboard)
    changes = {}
    if title:
        changes["title"] = title
    if description or clear_description:
        changes["description"] = "" if clear_description else description
    return Reply(_board_summary(dashboards.update(board["id"], changes)))


def add_to_dashboard(dashboard: str, interaction_id: str, title: str = "", width: str = "auto", height: str = "auto",
                     chart_type: str = "", source: str = "mcp") -> Reply:
    """Put the chart from render_chart or ask_for_chart (by its interaction_id) on a dashboard."""
    board = dashboards.resolve(dashboard)
    tile = dashboards.add_tile(board["id"], interaction_id, {"type": chart_type} if chart_type else None, title, width, height)
    return Reply({"dashboard_id": board["id"], "tile_id": tile["id"], "title": tile["title"], "position": tile["position"],
                  "chart_type": tile["chart"].get("type"), "next": "Call show_dashboard to show the dashboard to the user."})


def arrange_dashboard(dashboard: str, tile_id: str = "", position: int = -1, width: str = "", height: str = "", title: str = "",
                      source: str = "mcp") -> Reply:
    """With no tile_id, lay the whole dashboard out by best practice. Otherwise move, resize or rename one chart."""
    board = dashboards.resolve(dashboard)
    if not tile_id:
        return Reply(_board_summary(dashboards.arrange(board["id"])))
    changes = {key: value for key, value in (("width", width), ("height", height), ("title", title)) if value}
    if position >= 0:
        changes["position"] = position
    dashboards.update_tile(board["id"], tile_id, changes)
    return Reply(_board_summary(dashboards.get(board["id"])))


def remove_from_dashboard(dashboard: str, tile_id: str, source: str = "mcp") -> Reply:
    board = dashboards.resolve(dashboard)
    dashboards.remove_tile(board["id"], tile_id)
    return Reply(_board_summary(dashboards.get(board["id"])))


def show_dashboard(dashboard: str, refresh: bool = False, source: str = "mcp") -> Reply:
    board = dashboards.resolve(dashboard)
    board = dashboards.refresh(board["id"], source) if refresh else dashboards.get(board["id"])
    return Reply(_board_summary(board), dashboard=board)


def app_dashboard(board: dict) -> dict:
    """What the interactive dashboard view needs."""
    return {
        "title": board["title"], "description": board["description"],
        "tiles": [{"title": tile["title"], "width": tile["width"], "height": tile["height"], "error": tile["error"],
                   "chart": app_chart(tile["chart"] or {}),
                   **({} if (tile["chart"] or {}).get("spec") else {"columns": [c.get("name") for c in tile["columns"]], "rows": tile["rows"][:25]})}
                  for tile in board["tiles"]],
    }


# Described for the in-app tester. Names and parameters match the MCP tools.
CATALOG = [
    {"name": "list_data_sources", "description": "List the warehouse connections you can use (your own and public ones) and their SQL dialect.", "params": [], "fn": list_data_sources},
    {"name": "describe_data_source", "description": "Tables, columns, join keys and the SQL dialect rules for one data source. Read this before writing SQL.",
     "params": [{"name": "data_source", "type": "string", "required": True, "help": "Id or unique name"}], "fn": describe_data_source},
    {"name": "find_data", "description": "Find the tables and columns that look relevant to a question.",
     "params": [{"name": "data_source", "type": "string", "required": True}, {"name": "question", "type": "string", "required": True},
                {"name": "limit", "type": "integer", "default": 6}], "fn": find_data},
    {"name": "explore_table", "description": "Look at rows of a table, or the common values and range of one column.",
     "params": [{"name": "data_source", "type": "string", "required": True}, {"name": "table", "type": "string", "required": True, "help": "schema.table or table"},
                {"name": "column", "type": "string", "help": "Optional: a column to profile"}, {"name": "rows", "type": "integer", "default": 10}], "fn": explore_table},
    {"name": "run_query", "description": "Run a read-only SELECT in the source's dialect and get rows plus the recommended chart.",
     "params": [{"name": "data_source", "type": "string", "required": True}, {"name": "sql", "type": "text", "required": True},
                {"name": "max_rows", "type": "integer", "default": 100}], "fn": run_query},
    {"name": "render_chart", "description": "Run SQL and draw the chart that fits the data. Returns a PNG, the Vega-Lite spec and accessibility checks. Pass csv instead of a data source to chart data you already hold.",
     "params": [{"name": "data_source", "type": "string", "required": False, "help": "Leave empty when passing csv"}, {"name": "sql", "type": "text", "required": True},
                {"name": "csv", "type": "text", "required": False, "help": "Data from the request, header row first; queried as the table uploaded_data"},
                {"name": "chart_type", "type": "string", "default": "auto", "help": "auto, bar, grouped_bar, stacked_bar, line, area, scatter, donut, heatmap, histogram, kpi, table"},
                {"name": "x", "type": "string"}, {"name": "y", "type": "string"}, {"name": "color", "type": "string"},
                {"name": "title", "type": "string"}, {"name": "question", "type": "string", "help": "The question this answers; helps choose the chart"}], "fn": render_chart},
    {"name": "ask_for_chart", "description": "Ask in plain English. The app's LLM finds the data, writes the SQL, draws the chart and explains it.",
     "params": [{"name": "data_source", "type": "string", "required": False, "help": "Leave empty to analyse only the csv"}, {"name": "question", "type": "text", "required": True}, {"name": "csv", "type": "text", "required": False}], "fn": ask_for_chart},
    {"name": "review_chart", "description": "Have the judge model check an answer's SQL, chart and wording.",
     "params": [{"name": "interaction_id", "type": "string", "required": True}], "fn": review_chart},
    {"name": "rate_chart", "description": "Record up or down feedback on an answer.",
     "params": [{"name": "interaction_id", "type": "string", "required": True}, {"name": "rating", "type": "string", "required": True, "help": "up, down or none"},
                {"name": "reason", "type": "string"}, {"name": "comment", "type": "string"}], "fn": rate_chart},
    {"name": "list_dashboards", "description": "Your dashboards.", "params": [], "fn": list_dashboards},
    {"name": "create_dashboard", "description": "Make an empty dashboard.",
     "params": [{"name": "title", "type": "string", "required": True}, {"name": "description", "type": "string"}], "fn": create_dashboard},
    {"name": "edit_dashboard", "description": "Change a dashboard's title or description, so people can find it.",
     "params": [{"name": "dashboard", "type": "string", "required": True}, {"name": "title", "type": "string"},
                {"name": "description", "type": "text"}, {"name": "clear_description", "type": "boolean", "default": False}], "fn": edit_dashboard},
    {"name": "add_to_dashboard", "description": "Put a chart from render_chart or ask_for_chart on a dashboard.",
     "params": [{"name": "dashboard", "type": "string", "required": True, "help": "Id or unique title"},
                {"name": "interaction_id", "type": "string", "required": True}, {"name": "title", "type": "string"},
                {"name": "width", "type": "string", "default": "auto", "help": "auto (sized for the chart type), quarter, third, half, two_thirds or full"},
                {"name": "height", "type": "string", "default": "auto", "help": "auto, small, medium or large"},
                {"name": "chart_type", "type": "string", "help": "Optional: draw it as another type"}], "fn": add_to_dashboard},
    {"name": "arrange_dashboard", "description": "Lay a dashboard out by best practice, or move, resize or rename one chart.",
     "params": [{"name": "dashboard", "type": "string", "required": True}, {"name": "tile_id", "type": "string", "help": "Leave empty to lay out the whole dashboard"},
                {"name": "position", "type": "integer", "default": -1, "help": "0 is first; -1 leaves it where it is"},
                {"name": "width", "type": "string"}, {"name": "height", "type": "string"}, {"name": "title", "type": "string"}], "fn": arrange_dashboard},
    {"name": "remove_from_dashboard", "description": "Take a chart off a dashboard.",
     "params": [{"name": "dashboard", "type": "string", "required": True}, {"name": "tile_id", "type": "string", "required": True}], "fn": remove_from_dashboard},
    {"name": "show_dashboard", "description": "Show a dashboard's charts in their layout, optionally running every query again first.",
     "params": [{"name": "dashboard", "type": "string", "required": True}, {"name": "refresh", "type": "boolean", "default": False}], "fn": show_dashboard},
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
        kind = known[key]["type"]
        kwargs[key] = int(value) if kind == "integer" else (value is True or str(value).lower() in ("true", "1", "yes")) if kind == "boolean" else value
    missing = [p["name"] for p in item["params"] if p.get("required") and p["name"] not in kwargs]
    if missing:
        raise BadRequest(f"{name} needs: {', '.join(missing)}.")
    return item["fn"](**kwargs, source="mcp")
