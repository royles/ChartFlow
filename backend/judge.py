"""Review every answer: is the SQL right for the question, and is the chart a good one?

Two reviews run on each answer:

- Accessibility checks, always, with no model. They read the chart spec and report
  whether it can be read without colour vision, a pointer or a screen: titles, axis
  names, a text description, a colour-blind safe palette, a second visual channel,
  a zero baseline on bars, a readable number of categories.
- A judge model, when one is set (or the LLM, when the judge is "same as the LLM").
  It is shown the question, the SQL, the tables used, the result and the chart, and
  scores three things from 1 to 5: whether the SQL answers the question in the right
  dialect, whether the chart is the right and a meaningful one for the data, and
  whether the written answer is supported by the numbers.

The model review runs in the background after the answer is shown, so answers are
never slowed. Scores come from a model: treat them as a screening signal and calibrate
them against the thumbs.
"""

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from backend import audit, catalog, charts, dialects, model_settings, models, planner
from backend.charts import PALETTE
from backend.errors import BadRequest

log = logging.getLogger("chartflow")
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="judge")

_PROMPT = """You are a strict reviewer of data analysis. A user asked a question; an assistant wrote SQL and drew a chart.

Question: {question}

SQL dialect: {dialect_label}
Tables used:
{schema}

SQL:
{sql}

Result: {count} rows{truncated}. Columns: {columns}
First rows:
{rows}

Chart drawn: {chart_type} ({chart_reason}). Title: {title}.
Fields: {fields}. Notes: {notes}
Written answer: {narrative}

Review three things and reply with ONE JSON object and nothing else:
{{
 "sql": {{"score": 1-5, "answers_question": true or false, "issues": ["..."], "suggested_sql": "a corrected query or null"}},
 "chart": {{"score": 1-5, "appropriate_type": true or false, "meaningful": true or false, "issues": ["..."], "suggested_type": "bar|grouped_bar|stacked_bar|line|area|scatter|donut|heatmap|histogram|kpi|table or null"}},
 "narrative": {{"supported": true or false, "issues": ["..."]}},
 "summary": "one sentence verdict"
}}

SQL: does it answer exactly what was asked (right measure, grouping, filters, time range, join keys, no double counting)? Is it valid {dialect_label} that respects the tables and columns above? Does it return only what the chart needs? Score 5 only if you find nothing wrong.
Chart: set suggested_type only when a different type from {chart_type} would clearly show this data and question better, otherwise null. Is this the right kind of chart for this data shape and this question? Is it meaningful and honest (zero baseline for bars, not too many categories or series, sensible order, readable labels)? Could a colour-blind reader or a screen reader user get the same message from the title, the labels and the description?
Narrative: is every number and claim in the written answer supported by the result shown? Mark unsupported if any is not.
Keep each issue under 25 words. Use an empty list when there are none."""


def enabled() -> bool:
    return model_settings.judge_enabled()


def schedule(interaction_id: str) -> None:
    """Review in the background. A failure is recorded on the answer, not raised."""
    _pool.submit(_run_quietly, interaction_id)


def _run_quietly(interaction_id: str) -> None:
    try:
        review_now(interaction_id)
    except Exception:
        log.exception("Review failed for %s", interaction_id)


def review_now(interaction_id: str) -> dict:
    """Run the model review now and store it with the answer."""
    row = audit.get_row(interaction_id)
    cfg = model_settings.load()
    if not model_settings.judge_enabled(cfg):
        raise BadRequest("Set a judge model (or an LLM for it to reuse) on the Models page first.")
    if not row.get("sql") or not row.get("chart"):
        raise BadRequest("There is no query and chart to review for this answer.")
    review = dict(row.get("review") or {})
    role = model_settings.resolve(cfg, "judge")
    review["model"] = {"provider": cfg[role]["provider"], "model": cfg[role]["model"]}
    try:
        review["llm"] = _model_review(cfg, row)
        review["status"] = "done"
        review.pop("error", None)
    except Exception as exc:
        review["llm"] = None
        review["status"] = "failed"
        review["error"] = model_settings.redact(str(exc), cfg)[:400]
    review["reviewed_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    better = _better_chart(row, review) if review["status"] == "done" else None
    if better:
        audit.update_chart(interaction_id, better[0], better[1])
        return better[1]
    audit.update_review(interaction_id, review)
    return review


_CHART_FIELDS = ("type", "reason", "notes", "alternatives", "fields", "title", "description", "profile", "spec")


def _better_chart(row: dict, review: dict) -> tuple[dict, dict] | None:
    """Draw the answer again as the type the reviewer suggested, when that type fits the data and the person did not name one."""
    current = row.get("chart") or {}
    part = (review.get("llm") or {}).get("chart") or {}
    wanted = charts.normalize_type(part.get("suggested_type"))
    if not wanted or wanted in ("auto", current.get("type")) or not row.get("result_columns"):
        return None
    if charts.named_type(row["question"]) or re.search(r"\b(table|kpi|histogram)\b", row["question"], re.I):
        return None
    plan = charts.plan_chart(row["result_columns"], row.get("result_rows") or [], row["question"], {"type": wanted, "title": current.get("title")})
    if plan["type"] != wanted:
        return None
    plan["notes"] = [*plan["notes"], f"Changed from a {charts.pretty(current.get('type') or 'chart').lower()} chart: the reviewer found a {charts.pretty(wanted).lower()} chart shows this data better."]
    review = {**review, "chart_changed": {"from": current.get("type"), "to": wanted}, "checks": accessibility_checks(plan)}
    return {key: plan[key] for key in _CHART_FIELDS}, review


def _model_review(cfg: dict, row: dict) -> dict:
    chart = row["chart"]
    result_rows = row.get("result_rows") or []
    columns = row.get("result_columns") or []
    prompt = _PROMPT.format(
        question=row["question"],
        dialect_label=dialects.get(row.get("dialect") or "")["label"],
        schema=_schema_used(row),
        sql=row["sql"],
        count=row.get("row_count") if row.get("row_count") is not None else len(result_rows),
        truncated=" (truncated)" if row.get("truncated") else "",
        columns=", ".join(f"{c['name']} ({c['dtype']})" for c in columns),
        rows=planner._rows_text(columns, result_rows, 15),
        chart_type=chart.get("type"),
        chart_reason=chart.get("reason"),
        title=chart.get("title"),
        fields=chart.get("fields"),
        notes="; ".join(chart.get("notes") or []) or "none",
        narrative=row.get("narrative") or "(none)",
    )
    data = planner.parse_json(models.generate(cfg, prompt, "judge"))
    return {
        "sql": _part(data.get("sql"), ("answers_question",), ("suggested_sql",)),
        "chart": _part(data.get("chart"), ("appropriate_type", "meaningful"), ("suggested_type",)),
        "narrative": {
            "supported": bool((data.get("narrative") or {}).get("supported", True)),
            "issues": _issues((data.get("narrative") or {}).get("issues")),
        },
        "summary": str(data.get("summary") or "")[:300],
    }


def _part(raw, flags: tuple[str, ...], texts: tuple[str, ...]) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    try:
        score = max(1, min(5, int(round(float(raw.get("score"))))))
    except (TypeError, ValueError):
        score = None
    out = {"score": score, "issues": _issues(raw.get("issues"))}
    for flag in flags:
        out[flag] = bool(raw.get(flag, True))
    for text in texts:
        value = raw.get(text)
        out[text] = str(value).strip()[:4000] if value and str(value).strip().lower() != "null" else None
    return out


def _issues(raw) -> list[str]:
    return [str(item).strip()[:300] for item in (raw or []) if str(item).strip()][:6] if isinstance(raw, list) else []


def _schema_used(row: dict) -> str:
    if not row.get("source_id"):
        return "(unknown)"
    sql = str(row.get("sql") or "").lower()
    tables = [t for t in catalog.tables_of(row["source_id"], included_only=True) if re.search(rf"\b{re.escape(t['table_name'].lower())}\b", sql)]
    if not tables:
        return "(not listed)"
    return catalog.schema_text([catalog.public_table(t) for t in tables], with_samples=False)


def check(model: str = "") -> str:
    reply = models.generate(model_settings.load(), "Reply with the single word: ready", "judge")
    return f"The model replied: {reply[:120]}"


# --- accessibility checks (no model) ----------------------------------------------------------

def accessibility_checks(plan: dict) -> list[dict]:
    """Does the chart work without colour vision, a pointer or sight? Each check is pass, warn or fail."""
    checks: list[dict] = []
    spec = plan.get("spec")

    def add(key: str, label: str, status: str, detail: str) -> None:
        checks.append({"id": key, "label": label, "status": status, "detail": detail})

    if plan["type"] == "table" or spec is None:
        add("table", "Table", "pass", "A table is read by screen readers and needs no colour to understand.")
        return checks

    add("title", "Title", "pass" if str(plan.get("title") or "").strip() else "fail", plan.get("title") or "The chart has no title.")
    add("description", "Text description", "pass" if spec.get("description") else "fail",
        "The chart carries a plain-language description for screen readers." if spec.get("description") else "No description.")

    encodings = list(_encodings(spec))
    axes = [enc for enc in encodings if enc[0] in ("x", "y")]
    untitled = [name for name, enc in axes if enc.get("field") and not str(enc.get("title") or "").strip()]
    add("axis_titles", "Axis titles", "fail" if untitled else "pass", "Every axis is named." if not untitled else f"Unnamed axis: {', '.join(untitled)}.")

    colour = [enc for name, enc in encodings if name == "color" and enc.get("field")]
    if colour:
        scale = colour[0].get("scale") or {}
        safe = scale.get("range") == PALETTE or scale.get("scheme") in ("blues",)
        add("palette", "Colour-blind safe colours", "pass" if safe else "warn",
            "Colours come from the Okabe-Ito palette, chosen to be distinct for the common kinds of colour blindness." if safe else "Custom colours.")
        names = {name for name, _ in encodings}
        kind = plan["type"]
        redundant = "strokeDash" in names or "shape" in names or kind in ("grouped_bar", "heatmap")
        if kind == "donut":
            add("not_colour_only", "Not colour alone", "warn", "Slices are told apart by colour and a legend. Hover or the data table gives the exact shares.")
        elif kind == "stacked_bar":
            add("not_colour_only", "Not colour alone", "warn", "Stacked segments rely on colour and a legend. Switch to grouped bars or the table if that is a problem.")
        else:
            add("not_colour_only", "Not colour alone", "pass" if redundant else "warn",
                "A second channel (line style, marker shape, position or printed values) backs up colour." if redundant else "Colour is the only difference between series.")
        series = _series_count(plan)
        add("series", "Number of colours", "pass" if series <= 6 else "warn", f"{series} colours." + ("" if series <= 6 else " More than 6 are hard to tell apart."))
    else:
        add("palette", "Colour", "pass", "One colour, so there is nothing to confuse.")

    if plan["type"] in ("bar", "grouped_bar", "stacked_bar", "histogram"):
        zero = all((enc.get("scale") or {}).get("zero", True) is not False for name, enc in axes if enc.get("type") == "quantitative")
        add("baseline", "Bars start at zero", "pass" if zero else "fail", "Bar lengths are honest." if zero else "A truncated axis exaggerates differences.")

    count = plan.get("rows_drawn") or 0
    labelled = _labelled(spec)
    if plan["type"] in ("bar",) and count and not labelled:
        add("labels", "Values readable without a pointer", "warn", "Many bars: exact values appear on hover and in the data table.")
    elif plan["type"] in ("bar",) and labelled:
        add("labels", "Values readable without a pointer", "pass", "Values are printed on the bars.")
    add("tooltips", "Exact values", "pass", "Hover or focus shows the exact values, and the data table lists them all.")
    return checks


def _encodings(node):
    """(channel, definition) for every encoding in a Vega-Lite spec."""
    if isinstance(node, dict):
        encoding = node.get("encoding")
        if isinstance(encoding, dict):
            for name, definition in encoding.items():
                if isinstance(definition, dict):
                    yield name, definition
        for key, child in node.items():
            if key not in ("data", "encoding"):
                yield from _encodings(child)
    elif isinstance(node, list):
        for child in node:
            yield from _encodings(child)


def _mark_type(node: dict) -> str:
    """A mark may be written as a name ("rect") or as an object ({"type": "rect", ...})."""
    mark = node.get("mark")
    return mark.get("type", "") if isinstance(mark, dict) else str(mark or "")


def _labelled(spec: dict) -> bool:
    return any(isinstance(layer, dict) and _mark_type(layer) == "text" for layer in spec.get("layer", []))


def _series_count(plan: dict) -> int:
    spec = plan.get("spec") or {}
    values = (spec.get("data") or {}).get("values") or []
    for name, enc in _encodings(spec):
        if name == "color" and enc.get("field"):
            return len({row.get(enc["field"]) for row in values if isinstance(row, dict)}) or len(plan.get("fields", {}).get("y", []))
    return 1
