"""Dashboards: charts from separate answers, laid out together on one page.

A tile points at an answer (an interaction) and keeps the chart as it was drawn, so a dashboard opens
without touching the warehouse. Refreshing a dashboard runs each tile's SQL again and points the tile
at the new answer. Dashboards belong to the user who made them.

The layout follows dashboard design practice: a 12-column grid read left to right, top to bottom, in
the same order as the page source (so screen readers and keyboards meet the charts in the order they
are seen); headline numbers first, then trends, then breakdowns, and tables last; each chart sized
for its type; and rows of equal height that fill the width.
"""

import uuid
from datetime import datetime, timezone

from backend import audit, charts, db, security, service
from backend.errors import BadRequest, NotFound

WIDTHS = {"quarter": 3, "third": 4, "half": 6, "two_thirds": 8, "full": 12}
HEIGHTS = ("small", "medium", "large")
MAX_TILES = 24
SUGGESTED_TILES = 9  # more than this on one page is hard to take in; split into another dashboard

# The size each chart type reads best at, and its place in the reading order.
_FIT = {
    "kpi": (3, "small", 0),
    "line": (8, "medium", 1), "area": (8, "medium", 1),
    "bar": (6, "medium", 2), "grouped_bar": (6, "medium", 2), "stacked_bar": (6, "medium", 2),
    "donut": (4, "medium", 2), "scatter": (6, "medium", 2), "histogram": (6, "medium", 2),
    "heatmap": (12, "large", 3),
    "table": (12, "medium", 4),
}
_ROW_SPLITS = {1: 12, 2: 6, 3: 4, 4: 3}
TABLE_ROWS = 50
_HINT_KEYS = ("type", "x", "y", "color", "title", "sort_x", "sort_y", "error_bars", "forecast")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def fit(chart: dict) -> tuple[int, str, int]:
    """The best width, height and reading-order group for a chart."""
    kind = chart.get("type") or ("table" if not chart.get("spec") else "bar")
    width, height, group = _FIT.get(kind, (6, "medium", 2))
    if kind in ("line", "area") and chart.get("forecast"):
        width = 12
    if kind == "bar" and isinstance((chart.get("spec") or {}).get("height"), dict):
        height = "large"  # long lists of categories are drawn as tall horizontal bars
    return width, height, group


def _width(value) -> int:
    if isinstance(value, str) and value in WIDTHS:
        return WIDTHS[value]
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise BadRequest(f"width is one of {', '.join(WIDTHS)}.") from None
    if number not in WIDTHS.values():
        raise BadRequest(f"width is one of {', '.join(WIDTHS)}.")
    return number


def _height(value) -> str:
    if value not in HEIGHTS:
        raise BadRequest(f"height is one of {', '.join(HEIGHTS)}.")
    return value


def _title(value, fallback: str = "") -> str:
    return " ".join(str(value or "").split())[:120] or fallback


def _visible(dashboard_id: str) -> dict:
    row = db.one("SELECT * FROM dashboards WHERE id = ?", (str(dashboard_id or "").strip(),))
    if row is None or not security.can_see(row.get("username")):
        raise NotFound("That dashboard no longer exists.")
    return row


def resolve(ref: str) -> dict:
    """A dashboard of the caller's, by id or by a title unique among theirs."""
    ref = str(ref or "").strip()
    row = db.one("SELECT * FROM dashboards WHERE id = ?", (ref,))
    if row and security.can_see(row.get("username")):
        return row
    matches = db.many("SELECT * FROM dashboards WHERE lower(title) = lower(?) AND username = ? ORDER BY created_at", (ref, security.current_user()))
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise NotFound(f"No dashboard named {ref!r}.")
    raise BadRequest(f"More than one dashboard is named {ref!r}. Use an id: {', '.join(m['id'] for m in matches)}")


def _touch(dashboard_id: str) -> None:
    db.execute("UPDATE dashboards SET updated_at = ? WHERE id = ?", (_now(), dashboard_id))


def list_mine() -> list[dict]:
    return db.many(
        "SELECT d.id, d.title, d.description, d.created_at, d.updated_at, d.refreshed_at, "
        "(SELECT COUNT(*) FROM dashboard_tiles t WHERE t.dashboard_id = d.id) AS tiles "
        "FROM dashboards d WHERE d.username = ? ORDER BY d.updated_at DESC LIMIT 200",
        (security.current_user(),),
    )


def create(title: str, description: str = "") -> dict:
    title = _title(title)
    if not title:
        raise BadRequest("Give the dashboard a title.")
    dashboard_id = str(uuid.uuid4())
    stamp = _now()
    db.insert("dashboards", {
        "id": dashboard_id, "username": security.current_user(), "title": title,
        "description": str(description or "").strip()[:500], "created_at": stamp, "updated_at": stamp,
    })
    return get(dashboard_id)


def update(dashboard_id: str, payload: dict) -> dict:
    row = _visible(dashboard_id)
    fields = {}
    if "title" in payload:
        fields["title"] = _title(payload["title"])
        if not fields["title"]:
            raise BadRequest("A dashboard needs a title.")
    if "description" in payload:
        fields["description"] = str(payload["description"] or "").strip()[:500]
    if fields:
        db.update("dashboards", row["id"], fields)
    if "order" in payload:
        _reorder(row["id"], payload["order"])
    _touch(row["id"])
    return get(row["id"])


def delete(dashboard_id: str) -> None:
    row = _visible(dashboard_id)
    db.execute("DELETE FROM dashboards WHERE id = ?", (row["id"],))


def _tiles(dashboard_id: str) -> list[dict]:
    return db.many("SELECT * FROM dashboard_tiles WHERE dashboard_id = ? ORDER BY position, created_at", (dashboard_id,))


def _reorder(dashboard_id: str, order) -> None:
    current = [tile["id"] for tile in _tiles(dashboard_id)]
    order = [str(item) for item in order or []]
    if sorted(order) != sorted(current):
        raise BadRequest("order must list every tile on the dashboard once.")
    with db.connection() as conn:
        for position, tile_id in enumerate(order):
            conn.execute("UPDATE dashboard_tiles SET position = ? WHERE id = ?", (position, tile_id))


def _hint_of(chart: dict) -> dict:
    """The choices that drew a chart, so it can be drawn the same way again."""
    fields = chart.get("fields") or {}
    y = fields.get("y")
    hint = {"type": chart.get("type") or "auto", "x": fields.get("x") or "", "y": (y[0] if isinstance(y, list) and y else y) or "",
            "color": fields.get("color") or ""}
    hint.update({key: value for key, value in (chart.get("options") or {}).items() if key in _HINT_KEYS})
    return hint


def _clean_hint(hint: dict | None) -> dict:
    return {key: str(value) for key, value in (hint or {}).items() if key in _HINT_KEYS and value not in (None, "")}


def _draw(interaction_id: str, hint: dict) -> dict:
    hint = dict(hint)
    chart = service.rechart(interaction_id, hint.pop("type", "auto") or "auto", hint)
    chart.pop("accessibility", None)
    return chart


def add_tile(dashboard_id: str, interaction_id: str, hint: dict | None = None, title: str = "", width="auto", height: str = "auto") -> dict:
    """Put an answer's chart on a dashboard. Without a hint it is drawn as the answer last drew it.
    Width and height "auto" use the size that suits the chart type."""
    board = _visible(dashboard_id)
    tiles = _tiles(board["id"])
    if len(tiles) >= MAX_TILES:
        raise BadRequest(f"A dashboard holds up to {MAX_TILES} charts.")
    answer = audit.get_row(interaction_id)
    hint = _clean_hint(hint) or _hint_of(answer.get("chart") or {})
    chart = _draw(answer["id"], hint)
    best_width, best_height, _ = fit(chart)
    tile_id = str(uuid.uuid4())
    db.insert("dashboard_tiles", {
        "id": tile_id, "dashboard_id": board["id"], "interaction_id": answer["id"],
        "position": max((tile["position"] for tile in tiles), default=-1) + 1,
        "title": _title(title, chart.get("title") or answer["question"]),
        "width": best_width if width in ("auto", "", None) else _width(width),
        "height": best_height if height in ("auto", "", None) else _height(height),
        "hint": hint, "chart": chart, "created_at": _now(),
    })
    _touch(board["id"])
    return _tile_public(db.one("SELECT * FROM dashboard_tiles WHERE id = ?", (tile_id,)), {answer["id"]: answer})


def _tile_row(dashboard_id: str, tile_id: str) -> dict:
    board = _visible(dashboard_id)
    tile = db.one("SELECT * FROM dashboard_tiles WHERE id = ? AND dashboard_id = ?", (tile_id, board["id"]))
    if tile is None:
        raise NotFound("That chart is no longer on the dashboard.")
    return tile


def update_tile(dashboard_id: str, tile_id: str, payload: dict) -> dict:
    tile = _tile_row(dashboard_id, tile_id)
    fields = {}
    if "title" in payload:
        fields["title"] = _title(payload["title"]) or tile["title"]
    if "width" in payload:
        fields["width"] = _width(payload["width"])
    if "height" in payload:
        fields["height"] = _height(payload["height"])
    if "hint" in payload:
        hint = {**(tile["hint"] or {}), **_clean_hint(payload["hint"])}
        fields["hint"] = hint
        fields["chart"] = _draw(tile["interaction_id"], hint)
    db.update("dashboard_tiles", tile["id"], fields)
    if "position" in payload:
        order = [item["id"] for item in _tiles(tile["dashboard_id"]) if item["id"] != tile["id"]]
        try:
            position = max(0, min(len(order), int(payload["position"])))
        except (TypeError, ValueError):
            raise BadRequest("position is a number, from 0 for the first chart.") from None
        order.insert(position, tile["id"])
        _reorder(tile["dashboard_id"], order)
    _touch(tile["dashboard_id"])
    return _tile_public(db.one("SELECT * FROM dashboard_tiles WHERE id = ?", (tile["id"],)))


def arrange(dashboard_id: str) -> dict:
    """Lay the dashboard out by best practice: headline numbers, trends, breakdowns, then tables, each sized
    for its type, in rows of equal height that fill the width. Charts keep their order within each group."""
    board = _visible(dashboard_id)
    tiles = sorted(_tiles(board["id"]), key=lambda tile: (fit(tile.get("chart") or {})[2], tile["position"]))
    rows, row, used, last_group = [], [], 0, None
    for tile in tiles:
        width, height, group = fit(tile.get("chart") or {})
        # Headline numbers get a row of their own.
        if row and (used + width > 12 or (last_group == 0) != (group == 0)):
            rows.append(row)
            row, used = [], 0
        row.append([tile, width, height])
        used += width
        last_group = group
    if row:
        rows.append(row)
    with db.connection() as conn:
        position = 0
        for row in rows:
            _fill(row)
            tallest = max((HEIGHTS.index(height) for _, _, height in row), default=1)
            for tile, width, _ in row:
                conn.execute("UPDATE dashboard_tiles SET position = ?, width = ?, height = ? WHERE id = ?",
                             (position, width, HEIGHTS[tallest], tile["id"]))
                position += 1
    _touch(board["id"])
    return get(board["id"])


def _fill(row: list[list]) -> None:
    """Widen a row's charts so the row spans the grid: equal shares when it can, otherwise the last one grows."""
    spare = 12 - sum(width for _, width, _ in row)
    if spare <= 0:
        return
    if len(row) in _ROW_SPLITS and len({width for _, width, _ in row}) == 1:
        for item in row:
            item[1] = _ROW_SPLITS[len(row)]
        return
    for item in reversed(row):
        if item[1] + spare in WIDTHS.values():
            item[1] += spare
            return


def _row_of(tiles: list[dict], tile_id: str) -> list[dict]:
    """The tiles on the grid row that holds `tile_id`, found the way the page wraps them: in order, 12 columns to a row."""
    rows, row, used = [], [], 0
    for item in tiles:
        if row and used + item["width"] > 12:
            rows.append(row)
            row, used = [], 0
        row.append(item)
        used += item["width"]
    rows.append(row)
    return next(row for row in rows if any(item["id"] == tile_id for item in row))


def remove_tile(dashboard_id: str, tile_id: str) -> None:
    """Take a chart off. The charts left on its row are widened to fill the space, and later rows move up."""
    tile = _tile_row(dashboard_id, tile_id)
    neighbours = [item for item in _row_of(_tiles(tile["dashboard_id"]), tile["id"]) if item["id"] != tile["id"]]
    db.execute("DELETE FROM dashboard_tiles WHERE id = ?", (tile["id"],))
    if neighbours:
        row = [[item, item["width"], item["height"]] for item in neighbours]
        _fill(row)
        with db.connection() as conn:
            for item, width, _ in row:
                conn.execute("UPDATE dashboard_tiles SET width = ? WHERE id = ?", (width, item["id"]))
    _touch(tile["dashboard_id"])


def refresh(dashboard_id: str, source_kind: str = "api") -> dict:
    """Run every tile's query again. A tile that fails keeps its last chart and says why."""
    board = _visible(dashboard_id)
    for tile in _tiles(board["id"]):
        try:
            answer = audit.get_row(tile["interaction_id"])
            if answer.get("sql") and not answer.get("source_id"):
                raise BadRequest("This chart was drawn from data provided in the request, which is not kept, so it cannot be run again.")
            if not answer.get("sql") or not answer.get("source_id"):
                raise BadRequest("This chart has no query to run again.")
            hint = dict(tile["hint"] or {})
            out = service.make_chart(answer["source_id"], answer["sql"], hint, answer["question"], source_kind)
            db.update("dashboard_tiles", tile["id"], {"interaction_id": out["interaction_id"], "chart": out["chart"], "error": None})
        except (BadRequest, NotFound) as exc:
            db.update("dashboard_tiles", tile["id"], {"error": str(exc)})
        except Exception as exc:  # a warehouse error on one tile should not stop the others
            db.update("dashboard_tiles", tile["id"], {"error": f"The query could not run again: {exc}"})
    db.update("dashboards", board["id"], {"refreshed_at": _now()})
    _touch(board["id"])
    return get(board["id"])


def _tile_public(tile: dict, answers: dict | None = None) -> dict:
    answer = (answers or {}).get(tile["interaction_id"])
    if answer is None:
        answer = db.one("SELECT * FROM interactions WHERE id = ?", (tile["interaction_id"],)) or {}
    chart = tile.get("chart") or {}
    return {
        "id": tile["id"], "title": tile["title"], "width": tile["width"], "height": tile["height"], "position": tile["position"],
        "interaction_id": tile["interaction_id"], "hint": tile.get("hint") or {}, "chart": chart, "error": tile.get("error"),
        "question": answer.get("question"), "sql": answer.get("sql"), "source_id": answer.get("source_id"),
        "source_name": answer.get("source_name"), "row_count": answer.get("row_count"), "answered_at": answer.get("created_at"),
        "columns": answer.get("result_columns") or [], "rows": (answer.get("result_rows") or [])[:TABLE_ROWS],
        "row_total": len(answer.get("result_rows") or []),
    }


def get(dashboard_id: str) -> dict:
    board = _visible(dashboard_id)
    tiles = _tiles(board["id"])
    ids = [tile["interaction_id"] for tile in tiles]
    answers = {}
    if ids:
        marks = ", ".join("?" for _ in ids)
        answers = {row["id"]: row for row in db.many(f"SELECT * FROM interactions WHERE id IN ({marks})", tuple(ids))}
    return {**{key: board[key] for key in ("id", "title", "description", "created_at", "updated_at", "refreshed_at")},
            "owner": board["username"], "suggested_tiles": SUGGESTED_TILES, "tiles": [_tile_public(tile, answers) for tile in tiles]}


def png(tile: dict) -> bytes | None:
    spec = (tile.get("chart") or {}).get("spec")
    if not spec:
        return None
    try:
        return charts.render_png(spec)
    except Exception:  # an image is a convenience
        return None
