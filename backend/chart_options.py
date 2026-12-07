"""Options a person can turn on for a chart: the order of each axis, error bars and a forecast.

Each option is applied to a built Vega-Lite spec. When an option does not fit the chart or the data, the chart is left as it was and a
note says why, so a person is never shown something misleading.
"""

import copy
import re

from backend import forecast as fc

SORTS = ("auto", "asc", "desc", "value_desc", "value_asc")
ERROR_BARS = ("off", "auto", "ci", "stderr", "stdev")
EXTENT = {"auto": "ci", "ci": "ci", "stderr": "stderr", "stdev": "stdev"}
EXTENT_WORDS = {"ci": "95% confidence intervals of the mean", "stderr": "one standard error either side of the mean", "stdev": "one standard deviation either side of the mean"}
MAX_FORECAST_SERIES = 6

_FORECAST_WORDS = re.compile(r"\b(forecast\w*|predict\w*|projection|project(ed)? forward|extrapolat\w*|next \d+ (days|weeks|months|quarters|years))\b", re.IGNORECASE)
_ERROR_WORDS = re.compile(r"\b(error ?bars?|confidence intervals?|uncertainty|standard errors?|std ?dev\w*|standard deviations?|variability)\b", re.IGNORECASE)
_LOWER = re.compile(r"(^|_)(lower|low|lo|lcl|ci_low|ci_lower)(_|$)", re.IGNORECASE)
_UPPER = re.compile(r"(^|_)(upper|high|hi|ucl|ci_high|ci_upper)(_|$)", re.IGNORECASE)
_SPREAD = re.compile(r"(^|_)(std|stdev|stddev|sd|se|sem|stderr|std_err|error|err|margin|moe)(_|$)", re.IGNORECASE)


def clean(hint: dict, question: str = "") -> dict:
    """The options asked for in `hint`, with defaults taken from the wording of the question."""
    hint = hint or {}
    out = {}
    for axis in ("x", "y"):
        value = str(hint.get(f"sort_{axis}") or "auto").strip().lower()
        out[f"sort_{axis}"] = value if value in SORTS else "auto"
    bars = str(hint.get("error_bars") or "").strip().lower()
    bars = {"on": "auto", "true": "auto", "yes": "auto", "false": "off", "no": "off", "none": "off"}.get(bars, bars)
    out["error_bars"] = bars if bars in ERROR_BARS else ("auto" if _ERROR_WORDS.search(question or "") else "off")
    ahead = hint.get("forecast")
    if isinstance(ahead, str):
        ahead = ahead.strip().lower()
        ahead = int(ahead) if ahead.isdigit() else ("auto" if ahead in ("auto", "on", "true", "yes") else 0)
    elif isinstance(ahead, bool):
        ahead = "auto" if ahead else 0
    elif not isinstance(ahead, int):
        ahead = "auto" if _FORECAST_WORDS.search(question or "") else 0
    if isinstance(ahead, int):
        ahead = max(0, min(ahead, fc.MAX_HORIZON))
    out["forecast"] = ahead
    return out


def is_error_column(name: str) -> bool:
    return bool(_LOWER.search(name) or _UPPER.search(name) or _SPREAD.search(name))


def drop_error_measures(shape: dict) -> None:
    """With error bars on, spread and bound columns become the bars, not more measures to plot."""
    measures = shape.get("y") or []
    kept = [name for name in measures if not is_error_column(name)]
    if kept and len(kept) < len(measures):
        shape["y"] = kept[:1] if shape.get("fold") else kept
        if len(shape["y"]) == 1:
            shape.pop("fold", None)
            if shape["type"] in ("grouped_bar", "stacked_bar") and not shape.get("color"):
                shape["type"] = "bar"


def can_forecast(shape: dict, by_name: dict) -> bool:
    x = by_name.get(shape.get("x") or "")
    return bool(x) and x["role"] == "temporal" and len(shape.get("y") or []) >= 1 and not shape.get("count")


def can_error_bars(shape: dict) -> bool:
    return shape["type"] in ("bar", "grouped_bar", "line") and bool(shape.get("y")) and not shape.get("fold") and not shape.get("count")


# --- forecast -----------------------------------------------------------------------------------

def apply_forecast(spec: dict, shape: dict, by_name: dict, rows: list[list], names: list[str], keys: dict, ahead, notes: list) -> dict | None:
    """Replace a line chart with history plus a forecast: a dashed continuation, 80% and 95% bands, and a rule where the data ends."""
    if not ahead:
        return None
    if not can_forecast(shape, by_name) or shape["type"] not in ("line", "area"):
        notes.append("A forecast needs dates along the horizontal axis and a measure, drawn as a line.")
        return None
    measures = shape.get("y") or []
    if len(measures) > 1:
        notes.append(f"The forecast covers {measures[0]} only; it works on one measure at a time.")
    x, y, color = shape["x"], measures[0], shape.get("color")
    xi, yi = names.index(x), names.index(y)
    ci = names.index(color) if color else None
    groups: dict = {}
    for row in rows:
        moment = fc.parse(row[xi])
        if moment is None or row[yi] is None:
            continue
        groups.setdefault(row[ci] if ci is not None else None, {}).setdefault(moment, [row[xi], 0.0])[1] += float(row[yi])
    if len(groups) > MAX_FORECAST_SERIES:
        notes.append(f"No forecast: there are {len(groups)} series; forecasts are drawn for up to {MAX_FORECAST_SERIES}.")
        return None
    longest = max(groups.values(), key=len) if groups else {}
    grain = fc.grain_of(sorted(longest))
    if len(longest) < fc.MIN_POINTS or grain is None:
        notes.append("No forecast: it needs at least 6 evenly spaced dates (daily, weekly, monthly, quarterly or yearly)."
                     if grain is None else "No forecast: it needs at least 6 points of history.")
        return None
    horizon = ahead if isinstance(ahead, int) else fc.default_horizon(grain, len(longest))
    xk, yk, ck = keys[x], keys[y], keys[color] if color else None
    values = [dict(item, _part="Actual") for item in spec["data"]["values"]]
    summary, method, ends = [], "", []
    for series, points in groups.items():
        ordered = sorted(points.items())
        if len(ordered) < fc.MIN_POINTS or fc.grain_of([moment for moment, _ in ordered]) != grain:
            continue
        result = fc.forecast([value for _, (_, value) in ordered], grain, horizon)
        method = result["method"]
        (last_moment, (last_raw, last_value)) = ordered[-1]
        ends.append(last_raw)
        base = {ck: series} if ck else {}
        values.append({**base, xk: last_raw, yk: last_value, "_part": "Forecast",
                       "_lo80": last_value, "_hi80": last_value, "_lo95": last_value, "_hi95": last_value})
        for h, point in enumerate(result["points"], start=1):
            values.append({**base, xk: fc.like(last_raw, fc.step(last_moment, grain, h)), yk: round(point["value"], 6), "_part": "Forecast",
                           **{f"_{key}": round(point[key], 6) for key in ("lo80", "hi80", "lo95", "hi95")}})
        final = result["points"][-1]
        label = f"{series}: " if series is not None else ""
        summary.append(f"{label}{_number(final['value'])} by {fc.like(last_raw, fc.step(last_moment, grain, horizon))[:10]} "
                       f"(80% range {_number(final['lo80'])} to {_number(final['hi80'])})")
    if not summary:
        notes.append("No forecast: the series are too short or unevenly spaced.")
        return None
    spec = _forecast_spec(spec, values, xk, yk, ck, max(ends))
    notes.append(f"Forecast of the next {horizon} {grain[4] if horizon != 1 else grain[0]} by {method}. The dashed line is the forecast; "
                 "the shaded bands are 80% and 95% prediction intervals. It assumes the pattern so far carries on.")
    spec["description"] = f"{spec.get('description', '')} Forecast: {'; '.join(summary)}.".strip()
    return {"spec": spec, "info": {"horizon": horizon, "grain": grain[0], "method": method, "summary": summary}}


def _number(value: float) -> str:
    return f"{value:,.0f}" if abs(value) >= 100 else f"{value:,.2f}"


def _forecast_spec(spec: dict, values: list[dict], xk: str, yk: str, ck: str | None, last_x: str) -> dict:
    enc = spec.get("encoding") or {}
    x_enc = {key: value for key, value in (enc.get("x") or {"field": xk, "type": "temporal"}).items() if key != "sort"}
    x_enc["type"] = "temporal"
    y_enc = dict(enc.get("y") or {"field": yk, "type": "quantitative"})
    y_title = y_enc.get("title") or yk
    fmt = (y_enc.get("axis") or {}).get("format", ",.2~f")
    palette = (spec.get("usermeta") or {}).get("palette") or ["#0072B2"]
    colour = {"field": ck, "type": "nominal", "title": (enc.get("color") or {}).get("title", ck), "scale": {"range": palette}} if ck else {"value": palette[0]}
    forecast_only = [{"filter": "datum._part === 'Forecast'"}]
    band = lambda low, high, opacity: {  # noqa: E731
        "transform": forecast_only,
        "mark": {"type": "area", "opacity": opacity},
        "encoding": {"x": x_enc, "y": {"field": low, "type": "quantitative", "title": y_title}, "y2": {"field": high},
                     "color": colour},
    }
    tooltip = [
        {"field": xk, "type": "temporal", "title": x_enc.get("title", xk)},
        *([{"field": ck, "type": "nominal", "title": colour.get("title", ck)}] if ck else []),
        {"field": yk, "type": "quantitative", "title": y_title, "format": fmt},
        {"field": "_part", "type": "nominal", "title": "Kind"},
        {"field": "_lo80", "type": "quantitative", "title": "80% low", "format": fmt},
        {"field": "_hi80", "type": "quantitative", "title": "80% high", "format": fmt},
    ]
    line = {
        "mark": {"type": "line", "strokeWidth": 2.5},
        "encoding": {
            "x": x_enc, "y": {**y_enc, "title": y_title}, "color": colour,
            "strokeDash": {"field": "_part", "type": "nominal", "title": None, "scale": {"domain": ["Actual", "Forecast"], "range": [[1, 0], [6, 4]]}},
            **({"detail": {"field": ck, "type": "nominal"}} if ck else {}),
            "tooltip": tooltip,
        },
    }
    marks = {
        "transform": [{"filter": "datum._part === 'Actual'"}],
        "mark": {"type": "point", "filled": True, "size": 40},
        "encoding": {"x": x_enc, "y": {**y_enc, "title": y_title}, "color": colour,
                     **({"shape": {"field": ck, "type": "nominal", "legend": None}} if ck else {}), "tooltip": tooltip},
    }
    rule = {
        "data": {"values": [{xk: last_x}]},
        "mark": {"type": "rule", "strokeDash": [2, 3], "color": "#888888"},
        "encoding": {"x": {"field": xk, "type": "temporal"}},
    }
    label = {
        "data": {"values": [{xk: last_x}]},
        "mark": {"type": "text", "align": "left", "dx": 4, "dy": -4, "color": "#888888", "fontSize": 11, "text": "Forecast"},
        "encoding": {"x": {"field": xk, "type": "temporal"}, "y": {"value": 8}},
    }
    out = {key: spec[key] for key in ("$schema", "title", "description", "usermeta", "width", "height", "config") if key in spec}
    out["data"] = {"values": values}
    out["layer"] = [band("_lo95", "_hi95", 0.12), band("_lo80", "_hi80", 0.22), line, marks, rule, label]
    return out


# --- error bars -----------------------------------------------------------------------------------

def apply_error_bars(spec: dict, shape: dict, by_name: dict, prof: list[dict], rows: list[list], names: list[str], keys: dict, mode: str,
                     notes: list) -> bool:
    if mode == "off":
        return False
    if not can_error_bars(shape):
        notes.append("Error bars are drawn on bar, grouped bar and line charts with one measure"
                     + (" (stacked bars would hide them; switch to grouped bars)." if shape["type"] == "stacked_bar" else "."))
        return False
    y = shape["y"][0]
    base = _base_layer(spec)
    if base is None:
        return False
    enc = base["encoding"]
    horizontal = (enc.get("x") or {}).get("type") == "quantitative" and (enc.get("y") or {}).get("type") in ("nominal", "ordinal")
    cat, val = ("y", "x") if horizontal else ("x", "y")
    cat_enc, val_enc = enc[cat], enc[val]
    title = val_enc.get("title") or y
    others = [c for c in prof if c["role"] == "quantitative" and c["name"] != y]
    lower = next((c["name"] for c in others if _LOWER.search(c["name"])), None)
    upper = next((c["name"] for c in others if _UPPER.search(c["name"])), None)
    spread = next((c["name"] for c in others if _SPREAD.search(c["name"])), None)
    error = {cat: cat_enc}
    if "xOffset" in enc:
        error["xOffset"] = enc["xOffset"]
    if "color" in enc and shape["type"] == "line":
        error["color"] = enc["color"]
    line = shape["type"] == "line"
    mark = {"type": "errorband", "opacity": 0.22} if line else {"type": "errorbar", "ticks": {"size": 14}, "color": "#4a4a4a", "thickness": 1.5}
    if lower and upper:
        error[val] = {"field": keys[lower], "type": "quantitative", "title": title}
        error[val + "2"] = {"field": keys[upper]}
        said = f"Error bars run from {lower} to {upper}."
    elif spread:
        yk, sk = keys[y], keys[spread]
        for item in spec["data"]["values"]:
            if item.get(yk) is not None and item.get(sk) is not None:
                item["_err_lo"], item["_err_hi"] = item[yk] - abs(item[sk]), item[yk] + abs(item[sk])
        error[val] = {"field": "_err_lo", "type": "quantitative", "title": title}
        error[val + "2"] = {"field": "_err_hi"}
        said = f"Error bars show {y} plus or minus {spread}."
    else:
        groups = {}
        xi, ci = names.index(shape["x"]), names.index(shape["color"]) if shape.get("color") else None
        for row in rows:
            key = (row[xi], row[ci] if ci is not None else None)
            groups[key] = groups.get(key, 0) + 1
        if not groups or max(groups.values()) < 2:
            notes.append("No error bars: they need a spread. Return a standard deviation or standard error column, lower and upper bound columns, "
                         "or one row per observation so the spread can be worked out.")
            return False
        extent = EXTENT[mode]
        mark["extent"] = extent
        mean_title = f"Mean {title[0].lower() + title[1:]}" if title else "Mean"
        error[val] = {"field": keys[y], "type": "quantitative", "title": mean_title}
        base["encoding"][val] = {**{k: v for k, v in val_enc.items() if k not in ("field", "aggregate")}, "aggregate": "mean", "field": keys[y],
                                 "title": mean_title}
        base["encoding"]["tooltip"] = [
            {"field": cat_enc["field"], "type": cat_enc["type"], "title": cat_enc.get("title")},
            *([{"field": enc["color"]["field"], "type": "nominal", "title": enc["color"].get("title")}] if "color" in enc and enc["color"].get("field") else []),
            {"aggregate": "mean", "field": keys[y], "type": "quantitative", "title": "Mean", "format": ",.2f"},
            {"aggregate": "count", "type": "quantitative", "title": "Observations"},
        ]
        said = f"Bars show the mean; error bars show {EXTENT_WORDS[extent]}."
    for key in ("mark", "encoding"):
        spec.pop(key, None)
    spec["layer"] = [base, {"mark": mark, "encoding": error}]
    notes.append(said)
    return True


def _base_layer(spec: dict) -> dict | None:
    """The chart's main mark as one layer, without value labels (they would sit on top of the error bars)."""
    if "mark" in spec:
        return copy.deepcopy({"mark": spec["mark"], "encoding": spec["encoding"]})
    if "layer" in spec and spec["layer"]:
        first = spec["layer"][0]
        return copy.deepcopy({"mark": first["mark"], "encoding": {**spec.get("encoding", {}), **first.get("encoding", {})}})
    return None


# --- axis order -------------------------------------------------------------------------------------

def _encodings(node, channel: str):
    if isinstance(node, dict):
        enc = node.get("encoding")
        if isinstance(enc, dict) and isinstance(enc.get(channel), dict):
            yield node, enc[channel]
        for key in ("layer", "vconcat", "hconcat"):
            for child in node.get(key, []) or []:
                yield from _encodings(child, channel)


def axis_kind(spec: dict, channel: str) -> str | None:
    for _, enc in _encodings(spec, channel):
        if not enc.get("field") and not enc.get("aggregate"):
            continue
        kind = enc.get("type")
        if kind == "temporal" or (kind == "ordinal" and isinstance(enc.get("sort"), list)):
            return "time"
        if kind in ("nominal", "ordinal"):
            return "category"
        if kind == "quantitative":
            return "value"
    return None


def axes(spec: dict | None) -> dict:
    if not spec:
        return {}
    out = {}
    for channel in ("x", "y"):
        kind = axis_kind(spec, channel)
        if kind:
            title = next((enc.get("title") for _, enc in _encodings(spec, channel) if enc.get("title")), channel)
            out[channel] = {"kind": kind, "title": title}
    return out


def apply_sort(spec: dict, options: dict) -> None:
    for channel in ("x", "y"):
        mode = options.get(f"sort_{channel}", "auto")
        if mode == "auto":
            continue
        kind = axis_kind(spec, channel)
        other = "y" if channel == "x" else "x"
        measure = _heatmap_measure(spec)
        value = _value_field(spec, other)
        for _, enc in _encodings(spec, channel):
            if not enc.get("field") and not enc.get("aggregate"):
                continue
            if kind == "value" or enc.get("type") == "temporal":
                if mode in ("asc", "desc"):
                    enc.setdefault("scale", {})["reverse"] = mode == "desc"
                continue
            current = enc.get("sort")
            if mode in ("asc", "desc"):
                if isinstance(current, list) and kind == "time":
                    enc["sort"] = current if mode == "asc" else list(reversed(current))
                else:
                    enc["sort"] = "ascending" if mode == "asc" else "descending"
            else:
                order = None if not enc.get("field") else _order_by_value(spec, enc["field"], measure or (value[0] if value else None),
                                        "sum" if measure else (value[1] if value else "count"), mode == "value_desc")
                if order is not None:
                    enc["sort"] = order


def _order_by_value(spec: dict, field: str, measure: str | None, op: str, descending: bool) -> list | None:
    """Categories in order of their total (or mean, or count), worked out here: Vega-Lite drops a sort by value when layers disagree."""
    values = (spec.get("data") or {}).get("values") or []
    totals: dict = {}
    for item in values:
        if field not in item:
            continue
        number = item.get(measure) if measure else 1
        if not isinstance(number, (int, float)) or isinstance(number, bool):
            continue
        total, count = totals.get(item[field], (0.0, 0))
        totals[item[field]] = (total + number, count + 1)
    if not totals:
        return None
    score = (lambda pair: pair[0] / pair[1]) if op == "mean" else (lambda pair: pair[1]) if op == "count" else (lambda pair: pair[0])
    return sorted(totals, key=lambda key: score(totals[key]), reverse=descending)


def _value_field(spec: dict, channel: str) -> tuple[str, str] | None:
    """The measure on `channel` and how it is summed, so layered charts (bars with error bars) sort the same way in every layer."""
    for _, enc in _encodings(spec, channel):
        if enc.get("type") == "quantitative" and enc.get("field") and not enc.get("bin"):
            return enc["field"], enc.get("aggregate") or "sum"
    return None


def _heatmap_measure(spec: dict) -> str | None:
    for _, enc in _encodings(spec, "color"):
        if enc.get("type") == "quantitative" and enc.get("field"):
            x_kind, y_kind = axis_kind(spec, "x"), axis_kind(spec, "y")
            if x_kind in ("category", "time") and y_kind in ("category", "time"):
                return enc["field"]
    return None
