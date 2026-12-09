"""FastAPI application: JSON API, React UI, and the MCP endpoint."""

import base64
import csv
import io
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, Response

from backend import accesslog, advanced, audit, chats, charts, dashboards, flow_service, judge, live, model_settings, model_test, progress, security, service, stopping, tools, uploads, warehouse
from backend.errors import BadRequest, Forbidden, NotFound
from backend.mcp_server import mcp, transport_security
from backend.security import oauth, routes as auth_routes
from backend.security.middleware import PUBLIC_API, SecurityMiddleware
from backend.settings import ROOT, audit_retention_days

DIST = ROOT / "frontend" / "dist"

accesslog.install()
advanced.apply()

# The MCP route is registered on this app, not mounted under a sub-path.
# A Starlette Mount only matches /mcp/ (with a slash). MCP clients post to /mcp.
mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    json_response=True,
    stateless_http=True,
    transport_security=transport_security(),
    host="127.0.0.1",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # A mounted Starlette app does not run its own lifespan. The session
    # manager has to be started here or every MCP request fails.
    _call_quietly(security.bootstrap)
    _call_quietly(flow_service.announce)
    _call_quietly(lambda: audit.purge(audit_retention_days()))
    _call_quietly(service.ensure_sample)
    async with mcp.session_manager.run():
        yield


API_DESCRIPTION = """REST API for ChartFlow: data sources, queries, charts, chat and settings.

**Signed in to ChartFlow in this browser?** Then everything on this page works with your own session, including writes: no
token is needed.

**External clients (scripts, other services) use an API token.** Press **Authorize** and paste the token (just the token,
without the word Bearer); a token overrides your session. Make one on the app's **Access** page (choose the `api`
audience), or `POST /api/auth/tokens`. Tokens made for `mcp` only do not work here. From curl:

    curl -H "Authorization: Bearer $TOKEN" $APP_URL/api/data-sources"""

app = FastAPI(
    title="ChartFlow",
    description=API_DESCRIPTION,
    lifespan=lifespan,
    redirect_slashes=False,
    docs_url=None,
    swagger_ui_parameters={"persistAuthorization": True},
)

# Swagger sends the browser's session cookie by itself. For writes the app also wants the session's CSRF token, so the page
# reads it once from /api/auth/session and adds it to every request that changes data.
_CSRF_FOR_DOCS = """
    window.__csrf = "";
    fetch("api/auth/session", {credentials: "same-origin"}).then((r) => r.json()).then((s) => { window.__csrf = s.csrf || ""; }).catch(() => {});
    const ui = SwaggerUIBundle({
        requestInterceptor: (req) => {
            if (window.__csrf && !/^(GET|HEAD|OPTIONS)$/i.test(req.method) && !req.headers["X-CSRF-Token"]) {
                req.headers["X-CSRF-Token"] = window.__csrf;
            }
            return req;
        },"""


@app.get("/docs", include_in_schema=False)
def docs() -> HTMLResponse:
    page = get_swagger_ui_html(
        openapi_url="openapi.json", title="ChartFlow API", swagger_ui_parameters=app.swagger_ui_parameters
    ).body.decode()
    return HTMLResponse(page.replace("    const ui = SwaggerUIBundle({", _CSRF_FOR_DOCS, 1))
for route in mcp_app.routes:
    app.router.routes.insert(0, route)
app.add_middleware(SecurityMiddleware)
app.include_router(auth_routes.router)
app.include_router(oauth.router)


def _openapi() -> dict:
    """The API's OpenAPI document, with the bearer-token scheme that makes Swagger's Authorize button appear."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version="1.0.0", description=app.description, routes=app.routes)
    schema.setdefault("components", {})["securitySchemes"] = {
        "BearerToken": {
            "type": "http",
            "scheme": "bearer",
            "description": "An API token (audience `api`) from the Access page or `POST /api/auth/tokens`. Paste the token only.",
        }
    }
    for path, item in schema.get("paths", {}).items():
        if not path.startswith("/api/") or path in PUBLIC_API:
            continue
        for method, operation in item.items():
            if method in ("get", "post", "put", "patch", "delete"):
                operation["security"] = [{"BearerToken": []}]
                operation.setdefault("responses", {}).setdefault("401", {"description": "Missing, expired or revoked token."})
    app.openapi_schema = schema
    return schema


app.openapi = _openapi


def _call_quietly(func) -> None:
    try:
        func()
    except Exception:
        logging.getLogger("chartflow").exception("Startup task failed")


def _call(func):
    try:
        return func()
    except BadRequest as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Forbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "mcp_path": "/mcp"}


@app.get("/.well-known/flow-service.json", include_in_schema=False)
def flow_service_manifest() -> dict:
    """What this app offers and needs, for hubs such as WeaveFlow. Public; no secrets."""
    return flow_service.manifest()


@app.get("/api/peers")
def get_peers() -> dict:
    """The other Flow services in this workspace, as shared by a registry such as WeaveFlow. Names, URLs and capabilities; no secrets."""
    return flow_service.peers()


@app.put("/api/peers")
def put_peers(payload: dict) -> dict:
    """Replace the list of peers: `{"registry": {"name", "url"}, "peers": [...]}`. Admin only; WeaveFlow keeps it up to date."""
    return _call(lambda: flow_service.set_peers(payload))


# --- models and settings ----------------------------------------------------------------------

@app.get("/api/models")
def get_models() -> dict:
    return model_settings.public(model_settings.load())


@app.put("/api/models")
def put_models(payload: dict) -> dict:
    return _call(lambda: model_settings.save_update(payload))


@app.post("/api/models/test")
def test_model(payload: dict) -> dict:
    return _call(lambda: model_test.run(str(payload.get("role") or ""), payload.get("settings") or {}))


@app.get("/api/advanced")
def advanced_settings() -> dict:
    return advanced.public()


@app.put("/api/advanced")
def advanced_save(payload: dict) -> dict:
    return _call(lambda: advanced.update(payload))


# --- agents (MCP) -----------------------------------------------------------------------------

@app.get("/api/agent")
def agent() -> dict:
    return {"mcp_path": "/mcp", "transport": "streamable-http", "tools": tools.public_catalog()}


@app.post("/api/agent/call")
def agent_call(payload: dict) -> dict:
    """Run a tool the way an MCP client would, so it can be tried from the Agents page."""
    reply = _call(lambda: tools.call(str(payload.get("tool") or ""), payload.get("arguments") or {}))
    content = [{"type": "text", "text": json.dumps(reply.data, ensure_ascii=False, default=str)}]
    if reply.png:
        content.insert(0, {"type": "image", "mimeType": "image/png", "data": base64.b64encode(reply.png).decode()})
    return {"content": content, "data": reply.data}


# --- data sources -----------------------------------------------------------------------------

@app.get("/api/kinds")
def kinds() -> dict:
    return {"kinds": [{"id": key, **value} for key, value in warehouse.KINDS.items()]}


@app.get("/api/data-sources")
def list_data_sources() -> dict:
    return {"data_sources": service.list_data_sources()}


@app.post("/api/data-sources", status_code=201)
def create_data_source(payload: dict) -> dict:
    return _call(lambda: service.create_data_source(payload))


@app.post("/api/data-sources/test")
def test_connection(payload: dict) -> dict:
    return _call(lambda: service.test_connection(payload))


@app.post("/api/data-sources/choices")
def connection_choices(payload: dict) -> dict:
    """Read the catalogs or schemas a connection form could use. `what` is catalogs or schemas."""
    return _call(lambda: service.connection_choices(payload))


@app.post("/api/data-sources/advise")
def advise_sign_in(payload: dict) -> dict:
    """Recommendations for configuring sign-in, from fixed rules and, when `llm` is true, from the LLM. No secrets are sent."""
    from backend import auth_advice

    return _call(lambda: auth_advice.advise(payload, bool(payload.get("llm"))))


@app.post("/api/data-sources/parse-url")
def parse_jdbc_url(payload: dict) -> dict:
    """The host, port, database, HTTP path and TLS setting in a pasted Cloudera JDBC URL."""
    return _call(lambda: service.parse_jdbc_url(payload))


@app.get("/api/data-sources/{ref}")
def get_data_source(ref: str) -> dict:
    return _call(lambda: service.get_data_source(ref))


@app.patch("/api/data-sources/{ref}")
def update_data_source(ref: str, payload: dict) -> dict:
    return _call(lambda: service.update_data_source(ref, payload))


@app.delete("/api/data-sources/{ref}", status_code=204)
def delete_data_source(ref: str) -> None:
    _call(lambda: service.delete_data_source(ref))


@app.get("/api/data-sources/{ref}/starter-questions")
def starter_questions(ref: str) -> dict:
    return _call(lambda: service.starter_questions(ref))


@app.post("/api/data-sources/{ref}/starter-questions")
def remake_starter_questions(ref: str) -> dict:
    return _call(lambda: service.starter_questions(ref, remake=True))


@app.post("/api/data-sources/{ref}/refresh")
def refresh_catalog(ref: str, x_upload_id: str = Header(default="", max_length=100)) -> dict:
    return _call(lambda: service.refresh_catalog(ref, x_upload_id))


@app.get("/api/progress/{job_id}")
def job_progress(job_id: str) -> dict:
    job = progress.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Nothing is in progress under that id.")
    return job


@app.get("/api/data-sources/{ref}/schemas")
def list_schemas(ref: str) -> dict:
    return _call(lambda: {"schemas": warehouse.list_schemas(service.resolve(ref))})


@app.get("/api/data-sources/{ref}/schema")
def schema_model_view(ref: str) -> dict:
    """The inferred schema: links between tables, and each table's layer (bronze, silver, gold) and role (fact, dimension)."""
    return _call(lambda: service.schema_view(ref))


@app.post("/api/data-sources/{ref}/schema/infer")
def infer_schema(ref: str) -> dict:
    return _call(lambda: service.infer_schema(ref))


@app.patch("/api/data-sources/{ref}/schema/links")
def set_schema_link(ref: str, payload: dict) -> dict:
    """Confirm or reject an inferred link: `id` and `status` (inferred, confirmed or rejected)."""
    return _call(lambda: service.set_schema_link(ref, str(payload.get("id") or ""), str(payload.get("status") or "")))


@app.patch("/api/data-sources/{ref}/schema/tables/{table_id}")
def set_table_layer(ref: str, table_id: str, payload: dict) -> dict:
    """Set a table's layer by hand: auto, bronze, silver, gold or none."""
    return _call(lambda: service.set_table_layer(ref, table_id, str(payload.get("layer") or "")))


@app.get("/api/data-sources/{ref}/tables")
def list_tables(ref: str) -> dict:
    return _call(lambda: {"tables": service.list_tables(ref)})


@app.post("/api/data-sources/{ref}/tables/all")
def set_all_tables(ref: str, payload: dict) -> dict:
    return _call(lambda: {"tables": service.set_all_tables(ref, bool(payload.get("included")))})


@app.patch("/api/data-sources/{ref}/tables/{table_id}")
def update_table(ref: str, table_id: str, payload: dict) -> dict:
    return _call(lambda: service.update_table(ref, table_id, payload))


@app.get("/api/data-sources/{ref}/tables/{table_id}/preview")
def table_preview(ref: str, table_id: str, rows: int = 25) -> dict:
    return _call(lambda: service.table_preview(ref, table_id, rows))


@app.get("/api/data-sources/{ref}/tables/{table_id}/columns/{column}")
def column_values(ref: str, table_id: str, column: str) -> dict:
    return _call(lambda: service.column_values(ref, table_id, column))


@app.post("/api/data-sources/{ref}/find")
def find_data(ref: str, payload: dict) -> dict:
    return _call(lambda: service.find_data(ref, str(payload.get("question") or ""), int(payload.get("limit") or 6)))


@app.post("/api/data-sources/{ref}/query")
def run_query(ref: str, payload: dict) -> dict:
    return _call(lambda: service.run_query(ref, str(payload.get("sql") or ""), int(payload.get("max_rows") or 0)))


@app.post("/api/data-sources/{ref}/chart")
def make_chart(ref: str, payload: dict) -> dict:
    source = "ui" if payload.get("source") == "ui" else "api"
    hint = {key: payload.get(key) for key in ("type", "x", "y", "color", "title")}
    return _call(lambda: service.make_chart(ref, str(payload.get("sql") or ""), hint, str(payload.get("question") or ""), source))


@app.post("/api/data-sources/{ref}/builder")
def build_query(ref: str, payload: dict) -> dict:
    return _call(lambda: service.build_query(ref, payload))


@app.post("/api/data-sources/{ref}/ask")
def ask(ref: str, payload: dict) -> dict:
    source = "ui" if payload.get("source") == "ui" else "api"
    def answer():
        request_id = str(payload.get("request_id") or "")
        with stopping.watch(request_id), live.watch(request_id):
            return service.ask(
                ref, str(payload.get("question") or ""), source, str(payload.get("conversation_id") or ""),
                payload.get("upload_ids") or [], payload.get("files") or [],
            )

    return _call(answer)


@app.get("/api/questions/{request_id}/progress")
def question_progress(request_id: str) -> dict:
    """The steps a question asked with this `request_id` has taken so far, and what it is doing now."""
    found = live.get(request_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Nothing is in progress under that id.")
    return found


@app.post("/api/questions/{request_id}/stop")
def stop_question(request_id: str) -> dict:
    """Stop a question asked with this `request_id`. Nothing of it is saved to the chat."""
    return stopping.stop(request_id)


@app.post("/api/uploads")
def stage_upload(payload: dict) -> dict:
    return _call(lambda: uploads.stage(str(payload.get("content") or ""), str(payload.get("name") or ""), str(payload.get("conversation_id") or "")))


@app.delete("/api/uploads/{upload_id}", status_code=204)
def delete_upload(upload_id: str) -> None:
    _call(lambda: uploads.remove(upload_id))


@app.get("/api/data-sources/{ref}/conversations")
def list_conversations(ref: str) -> dict:
    return _call(lambda: {"conversations": chats.list_for_source(service.resolve(ref)["id"])})


# --- chats, answers, review, audit ------------------------------------------------------------

@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str) -> dict:
    return _call(lambda: chats.get(conversation_id))


@app.delete("/api/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str) -> None:
    _call(lambda: chats.delete(conversation_id))


# --- dashboards -------------------------------------------------------------------------------

@app.get("/api/dashboards")
def list_dashboards() -> dict:
    return {"dashboards": _call(dashboards.list_mine)}


@app.post("/api/dashboards", status_code=201)
def create_dashboard(payload: dict) -> dict:
    return _call(lambda: dashboards.create(str(payload.get("title") or ""), str(payload.get("description") or "")))


@app.get("/api/dashboards/{dashboard_id}")
def get_dashboard(dashboard_id: str) -> dict:
    return _call(lambda: dashboards.get(dashboard_id))


@app.patch("/api/dashboards/{dashboard_id}")
def update_dashboard(dashboard_id: str, payload: dict) -> dict:
    """Change the title or description, or set `order` to every tile id in the new order."""
    return _call(lambda: dashboards.update(dashboard_id, payload))


@app.delete("/api/dashboards/{dashboard_id}", status_code=204)
def delete_dashboard(dashboard_id: str) -> None:
    _call(lambda: dashboards.delete(dashboard_id))


@app.post("/api/dashboards/{dashboard_id}/refresh")
def refresh_dashboard(dashboard_id: str) -> dict:
    """Run every chart's query again."""
    return _call(lambda: dashboards.refresh(dashboard_id, "ui"))


@app.post("/api/dashboards/{dashboard_id}/arrange")
def arrange_dashboard(dashboard_id: str) -> dict:
    """Lay the dashboard out by best practice: headline numbers, trends, breakdowns, then tables, in full rows."""
    return _call(lambda: dashboards.arrange(dashboard_id))


@app.post("/api/dashboards/{dashboard_id}/tiles", status_code=201)
def add_tile(dashboard_id: str, payload: dict) -> dict:
    """Add an answer's chart. `hint` (type, x, y, color, sort_x, sort_y, error_bars, forecast) draws it as shown in the chat.
    width: auto (sized for the chart type), quarter, third, half, two_thirds or full. height: auto, small, medium or large."""
    return _call(lambda: dashboards.add_tile(
        dashboard_id, str(payload.get("interaction_id") or ""), payload.get("hint") or None, str(payload.get("title") or ""),
        payload.get("width") or "auto", str(payload.get("height") or "auto"),
    ))


@app.patch("/api/dashboards/{dashboard_id}/tiles/{tile_id}")
def update_tile(dashboard_id: str, tile_id: str, payload: dict) -> dict:
    return _call(lambda: dashboards.update_tile(dashboard_id, tile_id, payload))


@app.delete("/api/dashboards/{dashboard_id}/tiles/{tile_id}", status_code=204)
def remove_tile(dashboard_id: str, tile_id: str) -> None:
    _call(lambda: dashboards.remove_tile(dashboard_id, tile_id))


@app.get("/api/interactions/{interaction_id}")
def interaction(interaction_id: str) -> dict:
    return _call(lambda: audit.get(interaction_id))


@app.post("/api/interactions/{interaction_id}/feedback")
def feedback(interaction_id: str, payload: dict) -> dict:
    return _call(
        lambda: audit.rate(interaction_id, str(payload.get("rating") or ""), str(payload.get("reason") or ""), str(payload.get("comment") or ""))
    )


@app.post("/api/interactions/{interaction_id}/review")
def review(interaction_id: str) -> dict:
    return _call(lambda: judge.review_now(interaction_id))


@app.get("/api/interactions/{interaction_id}/chart")
def rechart(interaction_id: str, type: str = "auto", x: str = "", y: str = "", color: str = "", sort_x: str = "auto", sort_y: str = "auto",
            error_bars: str = "off", forecast: str = "0") -> dict:
    """Redraw a stored answer. sort_x / sort_y: auto, asc, desc, value_desc or value_asc. error_bars: off, auto, ci, stderr or stdev.
    forecast: 0 (off), auto, or a number of periods ahead."""
    options = {"sort_x": sort_x, "sort_y": sort_y, "error_bars": error_bars, "forecast": forecast}
    return _call(lambda: service.rechart(interaction_id, type, {"x": x, "y": y, "color": color, **options}))


@app.get("/api/interactions/{interaction_id}/image.{ext}")
def chart_image(interaction_id: str, ext: str) -> Response:
    if ext not in ("png", "svg"):
        raise HTTPException(status_code=404, detail="Not found.")
    row = _call(lambda: audit.get_row(interaction_id))
    spec = (row.get("chart") or {}).get("spec")
    if not spec:
        raise HTTPException(status_code=404, detail="That answer has no chart to download.")
    try:
        body = charts.render_png(spec) if ext == "png" else charts.render_svg(spec)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"The chart could not be rendered: {exc}") from exc
    media = "image/png" if ext == "png" else "image/svg+xml"
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="chart-{interaction_id[:8]}.{ext}"'})


@app.get("/api/interactions/{interaction_id}/data.csv")
def data_csv(interaction_id: str) -> Response:
    row = _call(lambda: audit.get_row(interaction_id))
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([c["name"] for c in row.get("result_columns") or []])
    for values in row.get("result_rows") or []:
        writer.writerow([_cell(value) for value in values])
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="data-{interaction_id[:8]}.csv"'})


def _cell(value):
    # A leading = + - @ makes spreadsheets run the cell as a formula.
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@") else value


@app.get("/api/audit")
def audit_list(source_id: str = "", rating: str = "", reviewed: str = "", limit: int = 50, offset: int = 0) -> dict:
    return _call(lambda: audit.list_items(source_id, rating, reviewed, limit, offset))


@app.get("/api/audit/export")
def audit_export(source_id: str = "", format: str = "jsonl") -> Response:
    if format not in ("jsonl", "csv"):
        raise HTTPException(status_code=400, detail="format must be jsonl or csv.")
    items = list(audit.export(source_id))
    if format == "jsonl":
        body = "".join(json.dumps(item, ensure_ascii=False, default=str) + "\n" for item in items)
        media = "application/x-ndjson"
    else:
        body, media = _audit_csv(items), "text/csv"
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="chartflow-audit.{format}"'})


_CSV_COLUMNS = (
    "id", "created_at", "username", "source", "source_name", "dialect", "question", "mode", "sql", "chart_type", "narrative", "row_count",
    "llm_provider", "llm_model", "rating", "rating_reason", "rating_comment", "sql_score", "chart_score", "narrative_supported",
    "judge_summary", "elapsed_ms", "error",
)


def _audit_csv(items: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(_CSV_COLUMNS)
    for item in items:
        llm = (item.get("review") or {}).get("llm") or {}
        flat = {
            **item, "rating": item["feedback"]["rating"], "rating_reason": item["feedback"]["reason"], "rating_comment": item["feedback"]["comment"],
            "sql_score": (llm.get("sql") or {}).get("score"), "chart_score": (llm.get("chart") or {}).get("score"),
            "narrative_supported": (llm.get("narrative") or {}).get("supported"), "judge_summary": llm.get("summary"),
        }
        writer.writerow([_cell(flat.get(column)) for column in _CSV_COLUMNS])
    return out.getvalue()


# --- the UI -----------------------------------------------------------------------------------

@app.get("/")
def index():
    page = DIST / "index.html"
    if page.is_file():
        return FileResponse(page)
    return {"message": "ChartFlow API is running. Build frontend/ to serve the UI.", "mcp_path": "/mcp"}


@app.get("/{asset_path:path}")
def frontend(asset_path: str):
    if asset_path.startswith("api") or asset_path == "mcp" or asset_path.startswith("mcp/"):
        raise HTTPException(status_code=404, detail="Not found.")
    candidate = _safe_file(asset_path)
    if candidate is not None:
        return FileResponse(candidate)
    if "." in Path(asset_path).name:
        raise HTTPException(status_code=404, detail="Not found.")
    page = DIST / "index.html"
    if page.is_file():
        return FileResponse(page)
    raise HTTPException(status_code=404, detail="Not found.")


def _safe_file(asset_path: str) -> Path | None:
    if not asset_path or ".." in asset_path.split("/"):
        return None
    candidate = (DIST / asset_path).resolve()
    if not str(candidate).startswith(str(DIST.resolve())):
        return None
    return candidate if candidate.is_file() else None
