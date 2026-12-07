"""MCP tools for agents that want to look at warehouse data and draw charts.

The tools call the same functions as the in-app tester (`backend.tools`), so what
works on the Agents page works for an external LLM. The endpoint is mounted at /mcp
on the FastAPI application (Streamable HTTP), on the same port as the UI.
"""

import json
import os

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from backend import advanced, flow_service, tools
from backend.errors import BadRequest, Forbidden, NotFound

mcp = MCPServer(
    "ChartFlow",
    instructions=(
        "ChartFlow draws charts. FIRST decide where the data is. If the user's message or the conversation already holds the "
        "data to plot (a pasted table, CSV, JSON, or numbers in the text or an attached file), call chart_data with it. Do not "
        "look in a data source and do not substitute sample or demo data. Only when the user asks about data that lives in a "
        "warehouse: call list_data_sources, then find_data on the likely source and read its `match` field. If match is none "
        "or weak, the source does not hold the answer: use data from the context if there is any, otherwise tell the user "
        "and ask; never chart an unrelated table. If match is good, call describe_data_source to read the tables, columns and "
        "SQL dialect rules (Trino or Impala), look at values with explore_table if needed, write one read-only SELECT that "
        "returns one row per point to plot, then call render_chart. Both chart tools pick the chart that fits the data and "
        "return a PNG, the Vega-Lite spec and accessibility checks. ask_for_chart does the whole warehouse job with the "
        "app's own LLM, if one is set."
    ),
)


def transport_security() -> TransportSecuritySettings:
    """Allow loopback, plus any hosts named in the environment.

    On Cloudera AI the public application hostname is assigned at deploy time and
    the process only binds to loopback. Host checking is turned off in that case
    unless allowed hosts are set on the Advanced page (CHARTFLOW_MCP_ALLOWED_HOSTS).
    """
    extra = advanced.hosts()
    if os.environ.get("CDSW_APP_PORT", "").strip() and not extra:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)

    hosts = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"]
    origins = [
        "http://127.0.0.1", "http://127.0.0.1:*", "http://localhost", "http://localhost:*", "http://[::1]", "http://[::1]:*",
    ]
    for item in extra:
        hosts.append(item)
        if ":" not in item and not item.endswith(":*"):
            hosts.append(f"{item}:*")
        origins.extend([f"http://{item}", f"https://{item}", f"http://{item}:*", f"https://{item}:*"])
    master = os.environ.get("CDSW_MASTER_IP", "").strip()
    if master:
        hosts.extend([master, f"{master}:*"])
        origins.extend([f"http://{master}", f"http://{master}:*", f"https://{master}", f"https://{master}:*"])
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)


def _content(reply: tools.Reply):
    text = json.dumps(reply.data, ensure_ascii=False, default=str)
    return [Image(data=reply.png, format="png"), text] if reply.png else text


def _guard(func):
    try:
        return _content(func())
    except (BadRequest, Forbidden, NotFound) as exc:
        raise ValueError(str(exc)) from exc


@mcp.tool()
def list_data_sources() -> str:
    """List the data sources (warehouse connections) you can use, your own and public ones, with their SQL dialect: trino or impala.

    Use this only when the question is about warehouse data. If the data to chart is already in the user's message or the
    conversation, call chart_data instead; the sample data source is not an answer to a question about other data.
    """
    return _guard(lambda: tools.list_data_sources())


@mcp.tool()
def describe_data_source(data_source: str) -> str:
    """Tables, columns with types, likely join keys, and the SQL dialect rules for a data source. Read this before writing SQL.

    data_source: data source id, or its exact name when unique.
    """
    return _guard(lambda: tools.describe_data_source(data_source))


@mcp.tool()
def find_data(data_source: str, question: str, limit: int = 6) -> str:
    """Find the tables and columns that look relevant to a plain-English question, best first.

    Check `match` in the reply: good, weak or none. On weak or none the data source does not hold the answer, so do not
    chart its tables; use chart_data with data from the conversation, or tell the user.
    """
    return _guard(lambda: tools.find_data(data_source, question, limit))


@mcp.tool()
def chart_data(data: str, chart_type: str = "auto", x: str = "", y: str = "", color: str = "", title: str = "", question: str = ""):
    """Draw data you already have as the chart that fits it, with no data source. Use this when the user's message or the
    conversation contains the data (a pasted table, CSV, JSON, or figures in the text): put the values into `data` and call it.
    Returns a PNG image, the Vega-Lite spec and accessibility checks. Always show the image to the user inline.

    data: CSV text with a header row, or JSON: a list of objects, or {"columns": [...], "rows": [[...]]}. One row per point to plot:
    a time or category column, then the measure(s), and at most one more category column to split into series. Use the
    user's values exactly as given; never invent or fill in numbers.
    chart_type is auto, bar, grouped_bar, stacked_bar, line, area, scatter, donut, heatmap, histogram, kpi or table; it is used
    only when it fits the data. x, y and color name columns. question helps choose the chart.
    """
    return _guard(lambda: tools.chart_data(data, chart_type, x, y, color, title, question))


@mcp.tool()
def explore_table(data_source: str, table: str, column: str = "", rows: int = 10) -> str:
    """Look at a table's rows, or, with column set, that column's most common values and its range.

    table: schema.table or just the table name.
    """
    return _guard(lambda: tools.explore_table(data_source, table, column, rows))


@mcp.tool()
def run_query(data_source: str, sql: str, max_rows: int = 100) -> str:
    """Run one read-only SELECT in the data source's dialect and return the rows, plus the chart that would fit them.

    Only tables listed by describe_data_source can be read. Row limits are added automatically.
    """
    return _guard(lambda: tools.run_query(data_source, sql, max_rows))


@mcp.tool()
def render_chart(
    data_source: str, sql: str, chart_type: str = "auto", x: str = "", y: str = "", color: str = "", title: str = "", question: str = ""
):
    """Run a SELECT and draw it as the chart that fits the data. Returns a PNG image, the Vega-Lite spec and accessibility checks.
    Always show the image to the user inline; the Vega-Lite spec can be drawn as an interactive chart.

    Write SQL that returns one row per point to plot: a time or category column, then the measure(s), and at most one more
    category column to split into series. chart_type is auto, bar, grouped_bar, stacked_bar, line, area, scatter, donut,
    heatmap, histogram, kpi or table; it is used only when it fits the data, otherwise the reason is returned and the
    best-fitting chart is drawn. x, y and color name result columns. question helps choose the chart.
    """
    return _guard(lambda: tools.render_chart(data_source, sql, chart_type, x, y, color, title, question))


@mcp.tool()
def ask_for_chart(data_source: str, question: str, csv: str = ""):
    """Ask in plain English. The app's own LLM finds the data, writes the SQL, draws the chart and explains it.

    Use this only for questions about warehouse data. If the data is already in the conversation, call chart_data instead.

    Returns a PNG image (show it to the user inline), the explanation, the SQL and an interaction_id. When no LLM is set in the app, it returns the tables
    that look relevant instead; then use describe_data_source, run_query and render_chart yourself.

    csv is optional CSV text (header row first, up to a few thousand rows) to analyse on its own or combine with the data source's tables.
    It is staged as a table named uploaded_data; values are used exactly as given.
    """
    return _guard(lambda: tools.ask_for_chart(data_source, question, csv))


@mcp.tool()
def review_chart(interaction_id: str) -> str:
    """Have the judge model check an answer's SQL, its chart and its wording. Needs a judge model, or an LLM, set in the app."""
    return _guard(lambda: tools.review_chart(interaction_id))


@mcp.tool()
def rate_chart(interaction_id: str, rating: str, reason: str = "", comment: str = "") -> str:
    """Record feedback on a chart, using the interaction_id from render_chart or ask_for_chart.

    rating: "up", "down", or "none" to withdraw an earlier rating.
    reason: for "down" only, one of wrong_data, wrong_sql, wrong_chart, hard_to_read, incomplete, other.
    """
    return _guard(lambda: tools.rate_chart(interaction_id, rating, reason, comment))


@mcp.tool()
def list_peers() -> dict:
    """Other Flow services in this workspace (such as DocFlow, ChartFlow and AgentFlow), what each offers and its MCP URL.

    Empty unless a registry such as IntelligentFlow has shared them. Use it to point a user at the right service.
    """
    return flow_service.peers()
