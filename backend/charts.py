"""Choose the visualisation that fits the data, and build it as a Vega-Lite spec.

The chart is chosen from the *shape of the result*: which columns are time,
categories or measures, how many distinct values each has, and how many rows
there are. The LLM (or an agent over MCP) may suggest a chart type and columns.
A suggestion is used only when it fits the shape; otherwise the recommendation
stands and the reason is reported.

Every spec is built to be readable without colour or a pointer: a colour-blind
safe palette with a second visual channel (dash, shape or direct labels), titles
on every axis, sorted bars that start at zero, tooltips, and a text description
that is also the chart's accessible name.
"""

import copy
import datetime as dt
import json
import re

from backend import chart_options
from backend.datashape import period_key, profile, safe_keys

MAX_CATEGORIES = 20  # categories on one axis before the rest are dropped
MAX_SERIES = 7  # colours in one chart before the rest are dropped
LABEL_LIMIT = 14  # bars labelled directly up to this many
# Colours are Okabe-Ito hues, darkened where needed so each mark reaches 3:1 against white (WCAG 1.4.11). Blue and
# vermillion lead because they are complementary and stay far apart for every kind of colour blindness. Colours 5 to 7 differ
# mainly in lightness, so past four series the dashes, shapes and labels carry the meaning.
PALETTE = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#4B0082", "#767676", "#000000"]
# The same series on a dark page (at least 4.5:1 against #18181B). The browser swaps one palette for the other.
DARK_PALETTE = ["#4FA8E0", "#F0A030", "#35C49A", "#E59BC6", "#B8A2FF", "#9CA3AF", "#FFFFFF"]
SHAPES = ["circle", "square", "triangle-up", "diamond", "cross", "triangle-down", "stroke", "wedge"]
DASHES = [[1, 0], [6, 3], [2, 2], [8, 2, 2, 2], [4, 4], [1, 3], [10, 3], [3, 1]]

CHART_TYPES = (
    "kpi", "bar", "grouped_bar", "stacked_bar", "line", "area", "scatter", "donut", "heatmap", "histogram", "table",
)
_PART_TO_WHOLE = re.compile(r"\b(share|proportion|percentage|percent|breakdown|split|composition|mix|make up|part of)\b", re.I)
_TREND = re.compile(r"\b(trend|trends|over time|growth|trajectory|progress|evolution|history|change[sd]?)\b", re.I)
_NOT_ADDITIVE = re.compile(r"(avg|average|mean|median|rate|ratio|pct|percent|price|score|margin|per_|_per)", re.I)
_COMPARE = re.compile(r"\b(compare|versus|vs\.?|against|side by side)\b", re.I)
_PERCENT_NAME = re.compile(r"(pct|percent|percentage|share|rate|ratio)", re.I)
_ALIASES = {
    "column": "bar", "columns": "bar", "bars": "bar", "barchart": "bar", "horizontal_bar": "bar", "hbar": "bar",
    "grouped": "grouped_bar", "clustered_bar": "grouped_bar", "stacked": "stacked_bar", "stack": "stacked_bar",
    "lines": "line", "time_series": "line", "trend": "line", "areas": "area", "points": "scatter", "scatterplot": "scatter",
    "scatter_plot": "scatter", "pie": "donut", "doughnut": "donut", "heat_map": "heatmap", "hist": "histogram",
    "distribution": "histogram", "number": "kpi", "metric": "kpi", "big_number": "kpi", "grid": "table", "auto": "auto",
}


def normalize_type(value) -> str | None:
    name = re.sub(r"[\s\-]+", "_", str(value or "").strip().lower())
    if not name:
        return None
    name = _ALIASES.get(name, name)
    return name if name == "auto" or name in CHART_TYPES else None


def pretty(name: str) -> str:
    text = re.sub(r"[_\-]+", " ", str(name)).strip()
    return text[:1].upper() + text[1:] if text else str(name)


# ---------------------------------------------------------------------------
# Choosing a chart


_NAMED = [
    (re.compile(r"\bstack(ed|ing)?\b", re.I), "stacked_bar"),
    (re.compile(r"\b(grouped|clustered|side[- ]by[- ]side)\b", re.I), "grouped_bar"),
    (re.compile(r"\b(pie|donut|doughnut)\b", re.I), "donut"),
    (re.compile(r"\bheat ?map\b", re.I), "heatmap"),
    (re.compile(r"\bhistogram\b", re.I), "histogram"),
    (re.compile(r"\bscatter\b", re.I), "scatter"),
    (re.compile(r"\bline (chart|graph|plot)\b|\bas a line\b", re.I), "line"),
    (re.compile(r"\barea (chart|graph)\b", re.I), "area"),
    (re.compile(r"\b(bar|column) (chart|graph)\b|\bas a bar\b", re.I), "bar"),
]


def named_type(question: str) -> str:
    """The chart type the question asks for in so many words, or ''."""
    text = str(question or "")
    return next((kind for pattern, kind in _NAMED if pattern.search(text)), "")


def plan_chart(columns: list[dict], rows: list[list], question: str = "", hint: dict | None = None) -> dict:
    """Recommend a chart for a result and build its spec.

    columns: [{"name", "dtype"}], rows: JSON-safe values. hint may hold type, x, y, color, title.
    """
    prof = profile(columns, rows)
    names = [column["name"] for column in prof]
    shape = _recommend(prof, rows, question)
    shape["notes"] = list(shape.get("notes", []))
    hint = hint or {}
    asked = normalize_type(hint.get("type"))

    if asked and asked != "auto":
        if asked in shape["alternatives"]:
            if asked != shape["type"]:
                shape = _retype(shape, asked, prof, rows, question)
        else:
            shape["notes"].append(
                f"A {pretty(asked).lower()} chart does not fit this data ({shape['reason'].rstrip('.')}), so a "
                f"{pretty(shape['type']).lower()} chart is shown."
            )
    _apply_field_hint(shape, hint, names, prof)
    options = chart_options.clean(hint, question)
    by_column = {c["name"]: c for c in prof}
    if options["forecast"] and shape["type"] not in ("line", "area") and chart_options.can_forecast(shape, by_column) and "line" in shape["alternatives"]:
        shape = _retype(shape, "line", prof, rows, question)
        _apply_field_hint(shape, {k: v for k, v in hint.items() if k != "type"}, names, prof)
        shape["reason"] = "Line chart, so the forecast can carry on from the history."
    if options["error_bars"] != "off":
        chart_options.drop_error_measures(shape)
    shape["options"] = options

    title = str(hint.get("title") or "").strip() or _default_title(shape)
    keys = dict(zip(names, safe_keys(names)))
    data_rows, trimmed = _limit_rows(shape, rows, names, {c['name']: c for c in prof})
    shape["notes"].extend(trimmed)
    description = _describe(shape, prof, rows, names, title)
    spec = None if shape["type"] == "table" else _build_spec(shape, prof, data_rows, names, keys, title, description)
    return {
        "type": shape["type"],
        "reason": shape["reason"],
        "notes": shape["notes"],
        "alternatives": shape["alternatives"],
        "fields": {key: shape.get(key) for key in ("x", "y", "color", "size") if shape.get(key)},
        "title": title,
        "description": description,
        "profile": prof,
        "rows_drawn": len(data_rows),
        "spec": spec,
        "options": options,
        "axes": chart_options.axes(spec),
        "can": {"forecast": chart_options.can_forecast(shape, by_column) and (shape["type"] in ("line", "area") or "line" in shape["alternatives"]),
                "error_bars": chart_options.can_error_bars(shape)},
        "forecast": shape.get("forecast"),
    }


def _recommend(prof: list[dict], rows: list[list], question: str) -> dict:
    n = len(rows)
    usable = [column for column in prof if column["role"] != "identifier"] or prof
    times = [c for c in usable if c["role"] in ("temporal", "ordinal_time")]
    measures = [c for c in usable if c["role"] == "quantitative"]
    cats = [c for c in usable if c["role"] == "nominal"]
    table_only = {"type": "table", "alternatives": ["table"], "x": None, "y": [], "color": None}

    if n == 0:
        return {**table_only, "reason": "The query returned no rows."}

    if not times and not cats:
        if not measures:
            return {**table_only, "reason": "No numeric column to plot."}
        if n == 1:
            if len(measures) == 1:
                return {"type": "kpi", "x": None, "y": [measures[0]["name"]], "color": None,
                        "reason": "One row with one number: shown as a single value.", "alternatives": ["kpi", "table"]}
            return {"type": "bar", "x": None, "y": [m["name"] for m in measures[:8]], "color": None, "fold": True,
                    "reason": "One row with several numbers: compared as bars.", "alternatives": ["bar", "table"]}
        if len(measures) == 1:
            return {"type": "histogram", "x": measures[0]["name"], "y": [], "color": None,
                    "reason": "One numeric column over many rows: its distribution.", "alternatives": ["histogram", "table"]}
        shape = {"type": "scatter", "x": measures[0]["name"], "y": [measures[1]["name"]], "color": None, "size": None,
                 "reason": "Two numeric columns: the relationship between them.", "alternatives": ["scatter", "table"]}
        if len(measures) == 3:
            shape["size"] = measures[2]["name"]
        return shape

    if times:
        axis = times[0]
        measures = [m for m in measures if m["name"] != axis["name"]]
        if not measures:
            return {**table_only, "reason": "A time column but no numeric column to plot over it."}
        series = next((c for c in cats if 1 < c["distinct"] <= 40), None)
        points = axis["distinct"]
        if len(measures) == 1 and len(times) > 1:
            wide, tall = sorted(times[:2], key=lambda c: c["distinct"], reverse=True)
            return {"type": "heatmap", "x": wide["name"], "y": [measures[0]["name"]], "color": tall["name"],
                    "reason": f"A measure across two time parts ({wide['name']} and {tall['name']}): a grid shows the pattern.",
                    "alternatives": ["heatmap", "table"]}
        if len(measures) == 1 and series:
            kind = "grouped_bar" if points <= 4 and not _TREND.search(question or "") else "line"
            return {"type": kind, "x": axis["name"], "y": [measures[0]["name"]], "color": series["name"],
                    "reason": f"A measure over time, split by {series['name']}.",
                    "alternatives": ["line", "area", "grouped_bar", "stacked_bar", "heatmap", "table"]}
        if len(measures) == 1:
            kind = "bar" if points <= 6 and not _TREND.search(question or "") else "line"
            reason = "A measure over time" + (": few periods, so bars." if kind == "bar" else ": a line shows the trend.")
            return {"type": kind, "x": axis["name"], "y": [measures[0]["name"]], "color": None, "reason": reason,
                    "alternatives": ["line", "area", "bar", "table"]}
        chosen = measures[:4]
        return {"type": "line", "x": axis["name"], "y": [m["name"] for m in chosen], "color": None, "fold": True,
                "independent": _scale_gap(chosen) > 20,
                "reason": "Several measures over time" + (", each on its own scale." if _scale_gap(chosen) > 20 else "."),
                "alternatives": ["line", "area", "table"]}

    if len(cats) == 1 and not measures:
        category = cats[0]
        if category["distinct"] < n and category["distinct"] <= 40:
            return {"type": "bar", "x": category["name"], "y": [], "color": None, "count": True,
                    "reason": f"Rows counted by {category['name']}.", "alternatives": ["bar", "donut", "table"]}
        return {**table_only, "reason": "A list of labels with nothing to measure."}

    if len(cats) == 1 and len(measures) >= 2 and n > 12 and cats[0]["distinct"] * 2 < n:
        return {"type": "scatter", "x": measures[0]["name"], "y": [measures[1]["name"]], "color": cats[0]["name"] if cats[0]["distinct"] <= 8 else None,
                "size": measures[2]["name"] if len(measures) > 2 else None,
                "reason": "Many rows with two numeric columns: the relationship between them, coloured by category.",
                "alternatives": ["scatter", "table"]}

    if len(cats) == 1:
        category = cats[0]
        if category["distinct"] > 60 and n > 60:
            return {**table_only, "reason": f"{category['distinct']} distinct categories is too many to read as a chart."}
        if len(measures) == 1:
            positive = all((v or 0) >= 0 for v in (row[_index(prof, measures[0]['name'])] for row in rows))
            donut_ok = 2 <= category["distinct"] <= 5 and positive
            alternatives = ["bar"] + (["donut"] if donut_ok else []) + ["table"]
            if donut_ok and _PART_TO_WHOLE.search(question or ""):
                return {"type": "donut", "x": category["name"], "y": [measures[0]["name"]], "color": None,
                        "reason": "Parts of a whole across few categories.", "alternatives": alternatives}
            return {"type": "bar", "x": category["name"], "y": [measures[0]["name"]], "color": None,
                    "reason": "A measure compared across categories.", "alternatives": alternatives}
        chosen = measures[:4]
        if _scale_gap(chosen) <= 20:
            return {"type": "grouped_bar", "x": category["name"], "y": [m["name"] for m in chosen], "color": None, "fold": True,
                    "reason": "Several measures of similar size compared across categories.",
                    "alternatives": ["grouped_bar", "stacked_bar", "table"]}
        return {"type": "bar", "x": category["name"], "y": [m["name"] for m in chosen], "color": None, "fold": True,
                "independent": True, "reason": "Several measures on different scales: one small chart each.",
                "alternatives": ["bar", "table"]}

    if len(cats) == 2 and len(measures) >= 1:
        first, second = sorted(cats, key=lambda c: c["distinct"], reverse=True)
        measure = measures[0]["name"]
        if second["distinct"] <= 6:
            # Bars side by side share one baseline, so they are the easiest to compare. Stacking only suits parts of a
            # whole, and only for totals and counts that can be added.
            stack = bool(_PART_TO_WHOLE.search(question or "")) and not _COMPARE.search(question or "") and not _NOT_ADDITIVE.search(measure)
            kind = "stacked_bar" if stack else "grouped_bar"
            why = "stacked, because the question asks for parts of a whole" if stack else "side by side so they compare on one baseline"
            return {"type": kind, "x": first["name"], "y": [measure], "color": second["name"],
                    "reason": f"{measure} by {first['name']}, split by {second['name']}: {why}.",
                    "alternatives": ["grouped_bar", "stacked_bar", "heatmap", "table"]}
        return {"type": "heatmap", "x": first["name"], "y": [measure], "color": second["name"],
                "reason": "Two categories with many values each: a grid shaded by the measure.",
                "alternatives": ["heatmap", "table"]}

    if len(measures) >= 2 and cats:
        return {"type": "scatter", "x": measures[0]["name"], "y": [measures[1]["name"]], "color": cats[0]["name"],
                "size": measures[2]["name"] if len(measures) > 2 else None,
                "reason": "Two numeric columns, coloured by category.", "alternatives": ["scatter", "table"]}

    return {**table_only, "reason": "The columns do not suggest one clear chart, so the data is shown as a table."}


def _retype(shape: dict, asked: str, prof: list[dict], rows: list[list], question: str) -> dict:
    """Switch to another type that fits the same columns."""
    out = dict(shape)
    out["type"] = asked
    out["reason"] = f"{pretty(asked)} chart as requested; it fits these columns."
    if asked in ("stacked_bar", "grouped_bar") and shape["type"] in ("line", "area", "bar") and shape.get("fold"):
        out["fold"] = True
    return out


def _apply_field_hint(shape: dict, hint: dict, names: list[str], prof: list[dict]) -> None:
    lookup = {name.lower(): name for name in names}

    def find(value):
        return lookup.get(str(value or "").strip().lower())

    roles = {column["name"]: column["role"] for column in prof}
    if shape["type"] in ("table", "kpi", "histogram"):
        return
    x, y, color = find(hint.get("x")), find(hint.get("y")), find(hint.get("color"))
    if x and shape["type"] != "donut":
        shape["x"] = x
        shape["notes"].append(f"Using {x} on the horizontal axis as requested.")
    elif x:
        shape["x"] = x
    if y and roles.get(y) == "quantitative":
        shape["y"] = [y]
        shape.pop("fold", None)
        shape["notes"].append(f"Measuring {y} as requested.")
    if color and color != shape.get("x") and shape["type"] != "donut":
        shape["color"] = color


def _scale_gap(measures: list[dict]) -> float:
    tops = [abs(m.get("max") or 0) for m in measures if m.get("max") is not None]
    tops = [value for value in tops if value > 0]
    return (max(tops) / min(tops)) if len(tops) > 1 else 1.0


def _index(prof: list[dict], name: str) -> int:
    return next(i for i, column in enumerate(prof) if column["name"] == name)


# ---------------------------------------------------------------------------
# Limiting what is drawn


def _limit_rows(shape: dict, rows: list[list], names: list[str], by_name: dict | None = None) -> tuple[list[list], list[str]]:
    """Keep the most important categories so the chart stays readable. For dates and periods, keep the latest."""
    by_name = by_name or {}
    notes: list[str] = []
    kind = shape["type"]
    if kind in ("table", "kpi", "histogram", "scatter") or not rows:
        return rows, notes
    index = {name: i for i, name in enumerate(names)}
    measure = (shape.get("y") or [None])[0]
    category, color = shape.get("x"), shape.get("color")
    out = rows

    if color and color in index and not shape.get("fold"):
        weights: dict = {}
        for row in out:
            weights[row[index[color]]] = weights.get(row[index[color]], 0) + (_number(row[index[measure]]) if measure else 1)
        if len(weights) > MAX_SERIES and kind not in ("heatmap",):
            if _is_time(by_name.get(color)):
                keep = set(_time_order(by_name[color], weights)[-MAX_SERIES:])
                notes.append(f"Only the latest {MAX_SERIES} {color} values are drawn; {len(weights) - MAX_SERIES} earlier ones are in the data.")
            else:
                keep = {key for key, _ in sorted(weights.items(), key=lambda pair: pair[1], reverse=True)[:MAX_SERIES]}
                notes.append(f"Only the {MAX_SERIES} largest {color} values are drawn; {len(weights) - MAX_SERIES} more are in the data.")
            out = [row for row in out if row[index[color]] in keep]

    nominal_axis = category and category in index and kind in ("bar", "grouped_bar", "stacked_bar", "donut", "heatmap")
    if nominal_axis:
        totals: dict = {}
        for row in out:
            totals[row[index[category]]] = totals.get(row[index[category]], 0) + (
                _number(row[index[measure]]) if measure and not shape.get("fold") else 1
            )
        limit = {"donut": 6, "heatmap": 40}.get(kind, MAX_CATEGORIES)
        if len(totals) > limit and _is_time(by_name.get(category)):
            keep = set(_time_order(by_name[category], totals)[-limit:])
            out = [row for row in out if row[index[category]] in keep]
            notes.append(f"Only the latest {limit} {category} values are drawn; {len(totals) - limit} earlier ones are in the data.")
        elif len(totals) > limit:
            keep = {key for key, _ in sorted(totals.items(), key=lambda pair: pair[1], reverse=True)[:limit]}
            out = [row for row in out if row[index[category]] in keep]
            notes.append(f"Only the top {limit} {category} values by {measure or 'count'} are drawn; {len(totals) - limit} more are in the data.")
    return out, notes


def sort_rows(plan: dict, columns: list[dict], rows: list[list]) -> list[list]:
    """Rows in time order along the chart's time axis (then its time series), for the data table under the chart."""
    by_name = {column["name"]: column for column in plan.get("profile") or []}
    names = [column["name"] for column in columns]
    fields = plan.get("fields") or {}
    order = [name for name in (fields.get("x"), fields.get("color")) if name in names and _is_time(by_name.get(name))]
    if not order or not rows:
        return rows
    ranks = {name: _time_rank(by_name[name], (row[names.index(name)] for row in rows)) for name in order}
    last = len(rows)
    return sorted(rows, key=lambda row: [ranks[name].get(row[names.index(name)], last) for name in order])


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------------------
# Titles and descriptions


def _default_title(shape: dict) -> str:
    kind, x, y, color = shape["type"], shape.get("x"), shape.get("y") or [], shape.get("color")
    measure = ", ".join(pretty(name) for name in y[:3])
    if kind == "kpi":
        return pretty(y[0]) if y else "Result"
    if kind == "histogram":
        return f"Distribution of {pretty(x)}"
    if kind == "scatter":
        return f"{pretty(y[0])} against {pretty(x)}" if y and x else "Scatter"
    if kind == "table":
        return "Query result"
    if shape.get("count"):
        return f"Count by {pretty(x)}"
    if x and y:
        title = f"{measure} by {pretty(x).lower()}"
        return f"{title} and {pretty(color).lower()}" if color else title
    return measure or "Result"


def _describe(shape: dict, prof: list[dict], rows: list[list], names: list[str], title: str) -> str:
    """Plain-language description of the chart, used as its accessible name."""
    kind = shape["type"]
    label = {"kpi": "Single value", "grouped_bar": "Grouped bar chart", "stacked_bar": "Stacked bar chart",
             "donut": "Donut chart", "table": "Table"}.get(kind, f"{pretty(kind)} chart" if kind != "heatmap" else "Heatmap")
    parts = [f"{label}: {title}."]
    if not rows:
        return parts[0] + " There is no data."
    index = {name: i for i, name in enumerate(names)}
    measure = (shape.get("y") or [None])[0]
    x = shape.get("x")
    if measure in index and not shape.get("fold"):
        values = [(row[index[x]] if x in index else None, _number(row[index[measure]])) for row in rows if row[index[measure]] is not None]
        if values:
            low, high = min(values, key=lambda v: v[1]), max(values, key=lambda v: v[1])
            if kind in ("line", "area") and len(values) > 1 and not shape.get("color"):
                parts.append(f"{len(values)} points. {pretty(measure)} goes from {_fmt(values[0][1])} at {values[0][0]} to {_fmt(values[-1][1])} at {values[-1][0]}, peaking at {_fmt(high[1])} ({high[0]}).")
            elif x in index and kind != "scatter":
                parts.append(f"{len(values)} values. Highest {_fmt(high[1])} ({high[0]}), lowest {_fmt(low[1])} ({low[0]}).")
            else:
                parts.append(f"{len(values)} values from {_fmt(low[1])} to {_fmt(high[1])}.")
    elif kind == "kpi" and measure in index:
        parts.append(f"{pretty(measure)} is {_fmt(_number(rows[0][index[measure]]))}.")
    parts.append(f"Based on {len(rows)} {'row' if len(rows) == 1 else 'rows'}.")
    return " ".join(parts)


def _fmt(value: float) -> str:
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------------------
# Building the Vega-Lite spec


def _number_format(column: dict) -> str:
    low, high = column.get("min"), column.get("max")
    if _PERCENT_NAME.search(column["name"]) and low is not None and low >= 0 and high is not None and high <= 1:
        return ".1%"
    if high is not None and abs(high) >= 10000:
        return ".3~s"
    return ",.4~g"


def _exact_format(column: dict) -> str:
    """For tooltips: the full value, not the compact form used on axes and labels."""
    low, high = column.get("min"), column.get("max")
    if _PERCENT_NAME.search(column["name"]) and low is not None and low >= 0 and high is not None and high <= 1:
        return ".1%"
    return ",d" if column.get("dtype") == "integer" else ",.2f"


def _date_label_format(values: list) -> str:
    stamps = [value for value in values if value is not None]
    if all(value.time() == dt.time() for value in stamps):
        return "%b %Y" if all(value.day == 1 for value in stamps) else "%d %b %Y"
    return "%d %b %Y %H:%M"


def _date_labels(column_values: list) -> dict:
    """Readable labels for date values that are shown as categories, such as "Jan 2025", keyed by the original value."""
    parsed = {}
    for value in dict.fromkeys(column_values):
        if value is None:
            continue
        try:
            moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return {}
        parsed[value] = moment
    if not parsed:
        return {}
    pattern = _date_label_format(list(parsed.values()))
    labels = {value: moment.strftime(pattern) for value, moment in parsed.items()}
    return labels if len(set(labels.values())) == len(labels) else {}


def _build_spec(shape, prof, rows, names, keys, title, description) -> dict:
    """Vega-Lite turns any field used as a date anywhere in the spec (even a tooltip) into a timestamp, so a date column shown as a
    category axis or legend would read as 1735689600000. Only the x axis of a line or area chart keeps real dates; the rest become labels."""
    spec = _build_spec_raw(shape, prof, rows, names, keys, title, description)
    options = shape.get("options") or {}
    by_name = {column["name"]: column for column in prof}
    made = chart_options.apply_forecast(spec, shape, by_name, rows, names, keys, options.get("forecast"), shape["notes"])
    if made:
        spec, shape["forecast"] = made["spec"], made["info"]
        if options.get("error_bars", "off") != "off":
            shape["notes"].append("Error bars are not drawn with a forecast; the forecast bands show its uncertainty.")
    else:
        chart_options.apply_error_bars(spec, shape, by_name, prof, rows, names, keys, options.get("error_bars", "off"), shape["notes"])
    keep = shape.get("x") if shape["type"] in ("line", "area") else None
    for column in prof:
        name = column["name"]
        if column["role"] != "temporal" or name == keep:
            continue
        key = keys[name]
        labels = _date_labels([row[names.index(name)] for row in rows])
        if not labels:
            continue
        for record in spec.get("data", {}).get("values", []):
            if record.get(key) in labels:
                record[key] = labels[record[key]]
        _relabel(spec, key, labels)
    chart_options.apply_sort(spec, options)
    return spec


def _relabel(node, key: str, labels: dict) -> None:
    if isinstance(node, dict):
        if node.get("field") == key:
            if node.get("type") == "temporal":
                node["type"] = "nominal"
            if isinstance(node.get("sort"), list):
                node["sort"] = [labels.get(item, item) for item in node["sort"]]
            elif node.get("sort") == "ascending" and node.get("type") in ("nominal", "ordinal"):
                node["sort"] = [labels[item] for item in sorted(labels)]
        for child in node.values():
            _relabel(child, key, labels)
    elif isinstance(node, list):
        for child in node:
            _relabel(child, key, labels)


def _build_spec_raw(shape, prof, rows, names, keys, title, description) -> dict:
    kind = shape["type"]
    by_name = {column["name"]: column for column in prof}
    data = [{keys[name]: value for name, value in zip(names, row)} for row in rows]
    x, color = shape.get("x"), shape.get("color")
    y_names = shape.get("y") or []
    spec: dict = {
        "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
        "title": {"text": title, "anchor": "start", "fontSize": 16},
        "description": description,
        "usermeta": {"embedOptions": {"actions": False}, "palette": PALETTE, "darkPalette": DARK_PALETTE},
        "data": {"values": data},
        "width": "container",
        "height": 340,
        "config": _config(),
    }
    tooltip = [_field(keys[c["name"]], _vl_type(c), pretty(c["name"]), by_name[c["name"]]) for c in prof]
    tooltip = [{k: v for k, v in item.items() if k not in ("axis", "scale", "sort", "legend")} for item in tooltip]

    def axis_title(name):
        return pretty(name)

    if kind == "kpi":
        measure = y_names[0]
        column = by_name[measure]
        spec.update(height=150, data={"values": data[:1]})
        spec["mark"] = {"type": "text", "fontSize": 64, "fontWeight": "bold", "color": PALETTE[0]}
        spec["encoding"] = {"text": {"field": keys[measure], "type": "quantitative", "format": ",.2~f" if abs(column.get("max") or 0) < 1e6 else ".3~s"}}
        return spec

    if kind == "histogram":
        spec["mark"] = {"type": "bar", "color": PALETTE[0]}
        spec["encoding"] = {
            "x": {"field": keys[x], "type": "quantitative", "bin": {"maxbins": 20}, "title": axis_title(x), "axis": {"format": _number_format(by_name[x])}},
            "y": {"aggregate": "count", "type": "quantitative", "title": "Number of rows"},
            "tooltip": [{"field": keys[x], "type": "quantitative", "bin": {"maxbins": 20}, "title": axis_title(x)}, {"aggregate": "count", "type": "quantitative", "title": "Rows"}],
        }
        return spec

    if kind == "scatter":
        enc = {
            "x": {"field": keys[x], "type": "quantitative", "title": axis_title(x), "scale": {"zero": False}, "axis": {"format": _number_format(by_name[x])}},
            "y": {"field": keys[y_names[0]], "type": "quantitative", "title": axis_title(y_names[0]), "scale": {"zero": False}, "axis": {"format": _number_format(by_name[y_names[0]])}},
            "tooltip": tooltip,
        }
        if color:
            enc["color"] = {"field": keys[color], "type": "nominal", "title": pretty(color), "scale": {"range": PALETTE}}
            enc["shape"] = {"field": keys[color], "type": "nominal", "title": pretty(color), "scale": {"range": SHAPES}}
        if shape.get("size"):
            enc["size"] = {"field": keys[shape["size"]], "type": "quantitative", "title": pretty(shape["size"])}
        spec["mark"] = {"type": "point", "filled": True, "opacity": 0.75, "size": 70}
        spec["encoding"] = enc
        return spec

    if kind == "heatmap":
        measure = y_names[0]
        spec["height"] = 380
        x_sort = _time_order(by_name[x], (row[names.index(x)] for row in rows)) if _is_time(by_name.get(x)) else None
        y_sort = _time_order(by_name[color], (row[names.index(color)] for row in rows)) if _is_time(by_name.get(color)) else None
        spec["layer"] = [
            {
                "mark": "rect",
                "encoding": {
                    "x": {"field": keys[x], "type": "ordinal" if x_sort else "nominal", "title": axis_title(x), "sort": x_sort, "axis": {"labelAngle": -40}},
                    "y": {"field": keys[color], "type": "ordinal" if y_sort else "nominal", "title": axis_title(color), "sort": y_sort},
                    "color": {"field": keys[measure], "type": "quantitative", "title": pretty(measure), "scale": {"scheme": "blues"}, "legend": {"format": _number_format(by_name[measure])}},
                    "tooltip": tooltip,
                },
            }
        ]
        if len(rows) <= 120:
            spec["layer"].append(
                {
                    "mark": {"type": "text", "fontSize": 11},
                    "encoding": {
                        "x": {"field": keys[x], "type": "ordinal" if x_sort else "nominal", "title": axis_title(x), "sort": x_sort},
                        "y": {"field": keys[color], "type": "ordinal" if y_sort else "nominal", "title": axis_title(color), "sort": y_sort},
                        "text": {"field": keys[measure], "type": "quantitative", "format": _number_format(by_name[measure])},
                        "color": {"condition": {"test": f"datum['{keys[measure]}'] > {_midpoint(by_name[measure])}", "value": "white"}, "value": "black"},
                    },
                }
            )
        return spec

    if kind == "donut":
        measure = y_names[0]
        spec["height"] = 340
        spec["transform"] = [
            {"joinaggregate": [{"op": "sum", "field": keys[measure], "as": "_total"}]},
            {"calculate": f"datum['{keys[measure]}'] / datum._total", "as": "_share"},
        ]
        spec["mark"] = {"type": "arc", "innerRadius": 70, "stroke": "white", "strokeWidth": 1}
        spec["encoding"] = {
            "theta": {"field": keys[measure], "type": "quantitative", "stack": True},
            "color": {"field": keys[x], "type": "nominal", "title": pretty(x), "scale": {"range": PALETTE}, "sort": {"field": keys[measure], "order": "descending"}},
            "order": {"field": keys[measure], "type": "quantitative", "sort": "descending"},
            "tooltip": [
                {"field": keys[x], "type": "nominal", "title": pretty(x)},
                {"field": keys[measure], "type": "quantitative", "title": pretty(measure), "format": _exact_format(by_name[measure])},
                {"field": "_share", "type": "quantitative", "title": "Share", "format": ".1%"},
            ],
        }
        return spec

    return _build_xy(spec, shape, by_name, rows, keys, tooltip)


def _build_xy(spec: dict, shape: dict, by_name: dict, rows: list[list], keys: dict, tooltip: list) -> dict:
    """Bar, grouped bar, stacked bar, line and area charts."""
    kind = shape["type"]
    x, color = shape.get("x"), shape.get("color")
    y_names = shape.get("y") or []
    fold = bool(shape.get("fold")) and bool(y_names)
    count = bool(shape.get("count"))
    if shape.get("independent") and fold:
        parts = []
        for name in y_names:
            sub = _build_xy({"width": "container", "height": 150}, {**shape, "y": [name], "fold": False, "independent": False}, by_name, rows, keys, tooltip)
            sub["title"] = {"text": pretty(name), "anchor": "start", "fontSize": 13}
            parts.append(sub)
        for key in ("width", "height"):
            spec.pop(key, None)
        spec["vconcat"] = parts
        return spec
    xcol = by_name.get(x) if x else None
    time_axis = bool(xcol) and xcol["role"] in ("temporal", "ordinal_time")
    cat_type = _vl_type(xcol) if xcol else "nominal"
    if kind not in ("line", "area") and cat_type == "temporal":
        cat_type = "ordinal"

    if fold:
        spec["transform"] = [{"fold": [keys[name] for name in y_names], "as": ["measure", "value"]}]
        value_field, value_title = "value", "Value"
        value_format = _number_format(by_name[y_names[0]])
        series_field, series_title = "measure", "Measure"
        cat_field, cat_title = (keys[x], pretty(x)) if x else ("measure", "Measure")
    else:
        value_field = keys[y_names[0]] if y_names else None
        value_title = pretty(y_names[0]) if y_names else "Number of rows"
        value_format = _number_format(by_name[y_names[0]]) if y_names else "d"
        series_field, series_title = (keys[color], pretty(color)) if color else (None, None)
        cat_field, cat_title = keys[x], pretty(x)

    if kind in ("grouped_bar", "stacked_bar") and not series_field:
        kind = "bar"
    horizontal = kind == "bar" and _horizontal(shape, by_name)

    value = {"type": "quantitative", "title": value_title, "axis": {"format": value_format}}
    if count:
        value["aggregate"] = "count"
    else:
        value["field"] = value_field
    if kind in ("bar", "grouped_bar", "stacked_bar"):
        value["scale"] = {"zero": True}
    names = list(keys)
    category = {"field": cat_field, "type": cat_type, "title": cat_title}
    if time_axis:
        category["sort"] = "ascending" if cat_type == "temporal" else _time_order(xcol, (row[names.index(x)] for row in rows))
    elif cat_type in ("nominal", "ordinal"):
        category["sort"] = "-x" if horizontal else "-y"
    if cat_type in ("nominal", "ordinal") and not time_axis:
        category["axis"] = {"labelLimit": 260} if horizontal else {"labelAngle": -40, "labelLimit": 200}

    encoding = {"y": category, "x": value} if horizontal else {"x": category, "y": value}
    if horizontal:
        spec["height"] = {"step": 26}
    tips = tooltip
    if fold:
        tips = ([{"field": cat_field, "type": cat_type, "title": cat_title}] if x else []) + [
            {"field": "measure", "type": "nominal", "title": "Measure"},
            {"field": "value", "type": "quantitative", "title": "Value", "format": value_format},
        ]
    elif count:
        tips = [{"field": cat_field, "type": cat_type, "title": cat_title}, {"aggregate": "count", "type": "quantitative", "title": "Rows"}]
    encoding["tooltip"] = tips

    series = {"field": series_field, "type": "nominal", "title": series_title, "scale": {"range": PALETTE}} if series_field else None
    if series and color and _is_time(by_name.get(color)):
        series["sort"] = _time_order(by_name[color], (row[names.index(color)] for row in rows))
    if kind == "bar" and not (fold and x):
        mark = {"type": "bar", "color": PALETTE[0], "cornerRadiusEnd": 2}
        if len(rows) <= LABEL_LIMIT:
            spec["encoding"] = {k: v for k, v in encoding.items() if k in ("x", "y")}
            spec["layer"] = [
                {"mark": mark, "encoding": {"tooltip": encoding["tooltip"]}},
                {
                    "mark": {"type": "text", "align": "left" if horizontal else "center",
                             "baseline": "middle" if horizontal else "bottom", "dx": 4 if horizontal else 0, "dy": 0 if horizontal else -3},
                    "encoding": {"text": {**({"aggregate": "count"} if count else {"field": value_field}),
                                          "type": "quantitative", "format": value_format}},
                },
            ]
        else:
            spec["mark"] = mark
            spec["encoding"] = encoding
        return spec

    if series:
        encoding["color"] = series
    if kind == "bar":
        spec["mark"] = {"type": "bar", "cornerRadiusEnd": 2}
    elif kind == "grouped_bar":
        spec["mark"] = {"type": "bar", "cornerRadiusEnd": 2}
        encoding["xOffset"] = {"field": series_field, "type": "nominal", **({"sort": series["sort"]} if "sort" in series else {})}
    elif kind == "stacked_bar":
        spec["mark"] = {"type": "bar"}
    elif kind == "area":
        spec["mark"] = {"type": "area", "line": True, "opacity": 0.45}
    else:
        spec["mark"] = {"type": "line", "point": {"filled": True, "size": 50}, "strokeWidth": 2.5}
        if series:
            encoding["strokeDash"] = {"field": series_field, "type": "nominal", "scale": {"range": DASHES}, "legend": None}
            encoding["shape"] = {"field": series_field, "type": "nominal", "scale": {"range": SHAPES}, "legend": None}
        else:
            encoding["color"] = {"value": PALETTE[0]}
    spec["encoding"] = encoding

    return spec


def _horizontal(shape, by_name) -> bool:
    if shape["type"] != "bar" or not shape.get("x") or (shape.get("fold") and shape.get("independent")):
        return False
    column = by_name.get(shape["x"])
    if not column or column["role"] not in ("nominal",):
        return False
    return column["distinct"] > 7 or (column.get("avg_length") or 0) > 12


def _midpoint(column: dict) -> float:
    low, high = column.get("min") or 0, column.get("max") or 0
    return (low + high) / 2


def _is_time(column: dict | None) -> bool:
    return bool(column) and column["role"] in ("temporal", "ordinal_time")


def _time_order(column: dict, values) -> list:
    """Distinct values in time order. Period labels such as 2024-Q3 or March sort by date, not alphabetically."""
    present = list(dict.fromkeys(value for value in values if value is not None))
    if column.get("dtype") == "period":
        return sorted(present, key=lambda value: (period_key(value) or ("", 0, 0))[1:])
    try:
        return sorted(present)
    except TypeError:
        return sorted(present, key=str)


def _time_rank(column: dict, values) -> dict:
    return {value: rank for rank, value in enumerate(_time_order(column, values))}


def _vl_type(column: dict) -> str:
    return {"temporal": "temporal", "ordinal_time": "ordinal", "quantitative": "quantitative"}.get(column["role"], "nominal")


def _field(key: str, kind: str, title: str, column: dict) -> dict:
    out = {"field": key, "type": kind, "title": title}
    if kind == "quantitative":
        out["format"] = _exact_format(column)
    return out


def _config() -> dict:
    return {
        "font": "Inter, ui-sans-serif, system-ui, sans-serif",
        "view": {"stroke": None},
        "axis": {"labelFontSize": 12, "titleFontSize": 12, "titleFontWeight": 600, "gridOpacity": 0.35},
        "legend": {"labelFontSize": 12, "titleFontSize": 12, "symbolSize": 120},
        "range": {"category": PALETTE},
    }


# ---------------------------------------------------------------------------
# Rendering to an image


def for_render(spec: dict, width: int = 760) -> dict:
    out = copy.deepcopy(spec)
    out["background"] = "white"
    _set_width(out, width)
    return out


def _set_width(node, width: int) -> None:
    """Server-side rendering has no container, so give every chart a fixed width."""
    if isinstance(node, dict):
        if node.get("width") == "container":
            node["width"] = width
        for key, child in node.items():
            if key != "data":
                _set_width(child, width)
    elif isinstance(node, list):
        for child in node:
            _set_width(child, width)


def render_png(spec: dict, width: int = 760) -> bytes:
    import vl_convert as vlc

    return vlc.vegalite_to_png(json.dumps(for_render(spec, width)), scale=2)


def render_svg(spec: dict, width: int = 760) -> str:
    import vl_convert as vlc

    return vlc.vegalite_to_svg(json.dumps(for_render(spec, width)))
