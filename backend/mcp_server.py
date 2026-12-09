"""MCP tools for agents that want to look at warehouse data and draw charts.

The tools call the same functions as the in-app tester (`backend.tools`), so what
works on the Agents page works for an external LLM. The endpoint is mounted at /mcp
on the FastAPI application (Streamable HTTP), on the same port as the UI.
"""

import json
import os

from mcp.server.apps import Apps, ResourceCsp, client_supports_apps
from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent

from backend import advanced, dashboards, flow_service, mcp_app, tools
from backend.errors import BadRequest, Forbidden, NotFound

DASHBOARD_IMAGES = 8

apps = Apps()
apps.add_html_resource(
    mcp_app.URI, mcp_app.html(), title="ChartFlow chart",
    description="The chart from render_chart or ask_for_chart, or a dashboard, drawn interactively. It loads nothing from the network.",
    csp=ResourceCsp(connect_domains=[], resource_domains=[]), prefers_border=True,
)


@apps.tool(resource_uri=mcp_app.URI, visibility=["model", "app"])
def render_chart(
    ctx: Context, sql: str, data_source: str = "", csv: str = "", chart_type: str = "auto", x: str = "", y: str = "", color: str = "",
    title: str = "", question: str = "", sort_x: str = "auto", sort_y: str = "auto", error_bars: str = "off", forecast: str = "0",
):
    """Run a SELECT and draw it as the chart that fits the data. Returns the chart, the Vega-Lite spec and accessibility checks.
    Hosts that support MCP Apps show the chart to the user as an interactive chart; other hosts get a PNG image to show inline.

    Write SQL that returns one row per point to plot: a time or category column, then the measure(s), and at most one more
    category column to split into series. chart_type is auto, bar, grouped_bar, stacked_bar, line, area, scatter, donut,
    heatmap, histogram, kpi or table; it is used only when it fits the data, otherwise the reason is returned and the
    best-fitting chart is drawn. x, y and color name result columns. question helps choose the chart.

    sort_x / sort_y: auto, asc, desc, value_desc or value_asc. error_bars: off, auto, ci, stderr or stdev; they use a standard
    deviation / standard error column or lower and upper columns when the SQL returns them, otherwise one row per observation.
    forecast: 0 (off), auto, or a number of periods ahead, for a measure over evenly spaced dates; drawn with 80% and 95% intervals.

    Data you already hold (from the conversation, a file or the prompt): pass it as csv (header row first). It goes to the
    temporary Scratchpad, whatever data_source is named (leave it empty): the SQL reads only the table uploaded_data, no data source
    is used or named, the data is not kept, and data_origin in the reply says the data came with the request. Use data_source
    for data held in the app.
    """
    return _guard(lambda: tools.render_chart(data_source, sql, chart_type, x, y, color, title, question,
                                             sort_x=sort_x, sort_y=sort_y, error_bars=error_bars, forecast=forecast, csv=csv), ctx)


@apps.tool(resource_uri=mcp_app.URI, visibility=["model", "app"])
def ask_for_chart(ctx: Context, question: str, data_source: str = "", csv: str = ""):
    """Ask in plain English. The app's own LLM finds the data, writes the SQL, draws the chart and explains it.

    Returns the chart (interactive in hosts that support MCP Apps, otherwise a PNG image to show inline), the explanation, the SQL
    and an interaction_id. When no LLM is set in the app, it returns the tables that look relevant instead; then use
    describe_data_source, run_query and render_chart yourself.

    csv is optional CSV text (header row first, up to a few thousand rows). It goes to the temporary Scratchpad as a table named
    uploaded_data; values are used exactly as given. With csv, only that data is used, whatever data_source is named: no data source
    is shown to the LLM or named in the reply, the data is not kept, and data_origin says the data came with the request.
    """
    return _guard(lambda: tools.ask_for_chart(data_source, question, csv), ctx)


@apps.tool(resource_uri=mcp_app.URI, visibility=["model", "app"])
def show_dashboard(ctx: Context, dashboard: str, refresh: bool = False):
    """Show a dashboard's charts in their layout: interactive in hosts that support MCP Apps, otherwise as PNG images in
    reading order. refresh runs every chart's query again first.

    dashboard: dashboard id, or its exact title when unique.
    """
    return _guard(lambda: tools.show_dashboard(dashboard, refresh, source="mcp"), ctx)


mcp = MCPServer(
    "ChartFlow",
    instructions=(
        "ChartFlow draws charts from a data warehouse. To answer a data question: call list_data_sources, then "
        "describe_data_source to read the tables, columns and the SQL dialect rules (Trino or Impala). Look at values with "
        "explore_table if you need to. Write one read-only SELECT that returns one row per point to plot, then call "
        "render_chart. It picks the chart that fits the data and returns it as an interactive chart (MCP Apps) or, for hosts without MCP Apps, a PNG, with the Vega-Lite spec and accessibility checks. "
        "ask_for_chart does the whole job with the app's own LLM, if one is set. To build a dashboard, draw each chart separately, "
        "then create_dashboard, add_to_dashboard with each interaction_id, arrange_dashboard to lay it out by best practice, and "
        "show_dashboard."
    ),
    extensions=[apps],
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


def _content(reply: tools.Reply, ctx: Context | None = None):
    """Hosts that support MCP Apps get the chart for the interactive view, and no PNG; other hosts get the PNG."""
    if reply.dashboard is not None:
        return _dashboard_content(reply, ctx)
    if reply.chart is not None and reply.chart.get("spec") and ctx is not None and client_supports_apps(ctx):
        data = dict(reply.data)
        data["chart"] = {key: value for key, value in data["chart"].items() if key != "vega_lite_spec"}
        data["chart"]["display"] = tools.INTERACTIVE_NOTE
        text = json.dumps(data, ensure_ascii=False, default=str)
        return CallToolResult(content=[TextContent(text=text)], structured_content={"chart": tools.app_chart(reply.chart)})
    text = json.dumps(reply.data, ensure_ascii=False, default=str)
    return [Image(data=reply.png, format="png"), text] if reply.png else text


def _dashboard_content(reply: tools.Reply, ctx: Context | None):
    board = reply.dashboard
    if ctx is not None and client_supports_apps(ctx):
        data = {**reply.data, "display": tools.INTERACTIVE_NOTE.replace("this chart as an interactive chart", "this dashboard interactively")}
        return CallToolResult(content=[TextContent(text=json.dumps(data, ensure_ascii=False, default=str))],
                              structured_content={"dashboard": tools.app_dashboard(board)})
    images = []
    for tile in board["tiles"][:DASHBOARD_IMAGES]:
        png = dashboards.png(tile)
        if png:
            images.append(Image(data=png, format="png"))
    data = {**reply.data, "display": (
        "The dashboard's charts are attached as PNG images in reading order; show them to the user inline, each under its title."
        + (f" Only the first {DASHBOARD_IMAGES} are attached." if len(board["tiles"]) > DASHBOARD_IMAGES else "")
    )}
    return [*images, json.dumps(data, ensure_ascii=False, default=str)]


def _guard(func, ctx: Context | None = None):
    try:
        return _content(func(), ctx)
    except (BadRequest, Forbidden, NotFound) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def list_data_sources() -> str:
    """List the data sources (warehouse connections) you can use, your own and public ones, with their SQL dialect: trino or impala."""
    return _guard(lambda: tools.list_data_sources())


@mcp.tool()
def describe_data_source(data_source: str) -> str:
    """Tables, columns with types, likely join keys, and the SQL dialect rules for a data source. Read this before writing SQL.

    data_source: data source id, or its exact name when unique.
    """
    return _guard(lambda: tools.describe_data_source(data_source))


@mcp.tool()
def find_data(data_source: str, question: str, limit: int = 6) -> str:
    """Find the tables and columns that look relevant to a plain-English question, best first."""
    return _guard(lambda: tools.find_data(data_source, question, limit))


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
def list_dashboards() -> str:
    """Your dashboards, with how many charts each holds."""
    return _guard(lambda: tools.list_dashboards())


@mcp.tool()
def create_dashboard(title: str, description: str = "") -> str:
    """Make an empty dashboard. Add charts to it with add_to_dashboard."""
    return _guard(lambda: tools.create_dashboard(title, description))


@mcp.tool()
def edit_dashboard(dashboard: str, title: str = "", description: str = "", clear_description: bool = False) -> str:
    """Change a dashboard's title and/or description (up to 500 characters). Write a description that says what it shows and who it is for."""
    return _guard(lambda: tools.edit_dashboard(dashboard, title, description, clear_description))


@mcp.tool()
def add_to_dashboard(dashboard: str, interaction_id: str, title: str = "", width: str = "auto", height: str = "auto", chart_type: str = "") -> str:
    """Put a chart from render_chart or ask_for_chart (by its interaction_id) on a dashboard, drawn as it was returned.

    width: auto (the size that suits the chart type), quarter, third, half, two_thirds or full. height: auto, small, medium or large.
    Leave both on auto unless the user asks; then call arrange_dashboard. Keep a dashboard to about nine charts.
    chart_type: optional, to draw it as another type that fits the data. title: a short title that says what the chart shows.
    """
    return _guard(lambda: tools.add_to_dashboard(dashboard, interaction_id, title, width, height, chart_type))


@mcp.tool()
def arrange_dashboard(dashboard: str, tile_id: str = "", position: int = -1, width: str = "", height: str = "", title: str = "") -> str:
    """With no tile_id, lay the dashboard out by best practice: headline numbers first, then trends, breakdowns and tables last,
    each sized for its type, in full rows of equal height, read left to right and top to bottom.

    With a tile_id, move one chart (position 0 is first), resize it (width / height as for add_to_dashboard) or rename it.
    """
    return _guard(lambda: tools.arrange_dashboard(dashboard, tile_id, position, width, height, title))


@mcp.tool()
def remove_from_dashboard(dashboard: str, tile_id: str) -> str:
    """Take a chart off a dashboard. The answer itself is kept."""
    return _guard(lambda: tools.remove_from_dashboard(dashboard, tile_id))


@mcp.tool()
def list_peers() -> dict:
    """Other Flow services in this workspace (such as DocFlow, ChartFlow and AgentFlow), what each offers and its MCP URL.

    Empty unless a registry such as WeaveFlow has shared them. Use it to point a user at the right service.
    """
    return flow_service.peers()
