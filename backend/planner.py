"""The built-in analyst: turn a question into SQL and a chart choice, then explain the result.

It works as a short loop. At each step the LLM replies with one JSON action:

- describe: read the columns and sample rows of other tables in the catalog
- sql: run a small exploratory query (distinct values, date range) and see the rows
- final: the query to chart, plus the chart the question asks for, if it names one

When the final query runs, a last call reads the result and writes the answer in
words. The chart itself is chosen by `charts.plan_chart` from the shape of the
result, so a suggestion here is only a hint.
"""

import json
import re
from collections.abc import Callable

from backend import catalog, dialects, live, models, numfmt, stopping
from backend.errors import BadRequest

PREVIEW_ROWS = 10

_PROMPT = """You are a careful data analyst. You answer a question by writing ONE SQL query whose result can be charted.

{rules}

{origin}
Tables you can use (use these names exactly as written):

{schema}
{joins}{others}{history}
Question: {question}

Reply with ONE JSON object and nothing else. Choose an action:
{{"action": "describe", "tables": ["schema.table"]}}  read other tables listed above that you have not seen in detail
{{"action": "sql", "purpose": "why", "sql": "SELECT ..."}}  run an exploratory query, e.g. distinct values of a column or a date range. At most {preview} rows come back.
{{"action": "final", "sql": "SELECT ...", "chart": {{"type": "auto", "x": null, "y": null, "color": null, "title": "short title", "forecast": 0, "error_bars": "off"}}, "assumptions": ["..."]}}  the query to chart

Rules for the final query:
- One read-only SELECT (a WITH clause is fine) using only the tables above, in the SQL dialect above.
- Aggregate in SQL so each row is one point to plot: a time or category column, then the measure(s). Add one more category column only to split into coloured series.
- Give every output column a short snake_case alias. Do not return unused columns, ids or free text.
- For a time series, truncate dates to the grain asked for (or month if unspecified) and ORDER BY the date itself, never by a text label (a label like 2024-Q3 or 'Mar 2024' sorts wrongly as text). Prefer returning a real date (date_trunc) over a formatted label.
- For rankings, ORDER BY the measure DESC and LIMIT 10 unless the question says otherwise.
- If a filter value is uncertain (spelling, case), check it with an exploratory query first.
- For a forecast or prediction, return the history as one row per evenly spaced date (no future rows; the app forecasts) and set chart.forecast to the number of periods asked for, or "auto".
- For error bars or uncertainty, also return the spread: a standard deviation (stddev_samp AS x_sd) or standard error column, or lower and upper columns; set chart.error_bars to "auto".
- Leave chart.type as "auto" unless the question names a chart type (bar, line, pie, scatter, heatmap, table...). The app picks the best chart for the data it gets back.
- Use only real data. Never invent, estimate or type in values: no VALUES lists, no literal numbers or strings as output columns, no made-up rows. Every output column must be a table column or an aggregate or expression of table columns.
- Keep each column's own name. Never alias a column as the name of a different column (do not return email AS vin). Join only on columns that hold the same kind of value (id to id, not id to a name or email), and aggregate SUM or AVG only over numeric columns.
- If the tables cannot answer the question, say so with a final query on the closest real columns and put the gap in "assumptions"; do not fabricate.
- Tables named uploaded_... are data the person attached to this chat. Query them like any other table: they are real data. They may be the only table a question needs, or be joined to the other tables on matching columns. Use their column names exactly as listed.
- State any assumption you made (date range, metric definition) in "assumptions".
"""

_INTERPRET = """You are explaining a chart to a business reader.

Question: {question}
SQL: {sql}
Result: {count} rows{truncated}. Columns: {columns}
First rows:
{rows}

The app drew: {chart}.
{assumptions}{origin}
Reply with ONE JSON object and nothing else:
{{"narrative": "Two to four sentences. Start with the direct answer, quoting the key numbers. Then one notable pattern or caveat. Use only numbers and values that appear in the result; never add facts from elsewhere. Write numbers the way a person would: thousands separators, at most two decimals (194,091.65, never 194091.65000000029), and a unit or currency only when the column name or question gives one (a name ending in _k or saying thousands means the figure is in thousands: write 194.1k or 194,091.65k, not a bigger number). Say so if the result is empty or truncated.", "title": "A clear chart title of at most 70 characters"}}"""


_LENIENT = json.JSONDecoder(strict=False)  # models often put raw line breaks inside strings, such as multi-line SQL
_THINKING = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.DOTALL | re.IGNORECASE)


def _load(span: str):
    for candidate in (span, re.sub(r",\s*([}\]])", r"\1", span)):
        try:
            return _LENIENT.decode(candidate)
        except ValueError:
            continue
    return None


def parse_json(text: str) -> dict:
    """The first top-level JSON object in a model reply, even inside a code fence, after some words or after its reasoning.

    An object that cannot be read is skipped whole: falling back to an object nested inside it (such as its "chart") would
    lose the action.
    """
    cleaned = _THINKING.sub("", str(text or ""))
    cleaned = re.sub(r"^```(?:json)?|```$", "", cleaned.strip(), flags=re.MULTILINE).strip()
    start = cleaned.find("{")
    while start != -1:
        depth, in_string, escaped, end = 0, False, False, -1
        for index in range(start, len(cleaned)):
            char = cleaned[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        if end == -1:
            break
        value = _load(cleaned[start : end + 1])
        if isinstance(value, dict):
            return value
        start = cleaned.find("{", end + 1)
    raise BadRequest("The model did not reply with a JSON object.")


def _rows_text(columns: list[dict], rows: list[list], limit: int, readable: bool = False) -> str:
    """The first rows as text. `readable` rounds floating-point values (194091.65000000029 becomes 194,091.65)."""
    if not rows:
        return "(no rows)"
    show = numfmt.cell if readable else (lambda value: "" if value is None else str(value))
    lines = [" | ".join(column["name"] for column in columns)]
    for row in rows[:limit]:
        lines.append(" | ".join(show(value)[:40] for value in row))
    return "\n".join(lines)


def run(
    cfg: dict,
    source: dict,
    question: str,
    shown: list[dict],
    others: list[dict],
    joins: list[dict],
    history: list[dict],
    execute: Callable[[str, int], dict],
    describe: Callable[[list[str]], list[dict]],
    max_steps: int,
) -> dict:
    """Plan the query. Returns {sql, chart, assumptions, steps, result} where result is the final query's output.

    execute(sql, max_rows) runs a checked query and returns {columns, rows, truncated, ...} or raises BadRequest.
    describe(names) returns catalog tables by "schema.table" name.
    """
    dialect = source["dialect"]
    prompt = _PROMPT.format(
        rules=dialects.rules_text(dialect),
        origin=(
            "Data: the person gave you this data in their request. It is not held in any data source, so never mention a data source "
            f"or a warehouse; call it the data you provided (queried with DuckDB SQL)."
            if source.get("kind") == "context" else f"Data source: {source['name']} ({dialects.get(dialect)['label']})."
        ),
        schema=catalog.schema_text(shown),
        joins=("\nLikely join keys (same column in several tables): "
               + "; ".join(f"{item['column']} in {', '.join(item['tables'])}" for item in joins) + "\n") if joins else "",
        others=("\nOther tables available (ask with describe): " + ", ".join(
            f"{t.get('qualified') or t['table']}" + (f" ({t['description'][:60]})" if t.get("description") else "") for t in others[:40]
        ) + "\n") if others else "",
        history=_history_text(history),
        question=question,
        preview=PREVIEW_ROWS,
    )
    transcript: list[str] = []
    steps: list[dict] = []
    last_error = ""
    for number in range(1, max_steps + 1):
        stopping.check()
        final_chance = number == max_steps
        suffix = "\nThis is your last step: reply with the final action." if final_chance else ""
        live.phase("thinking", f"{cfg['llm']['model']} is " + ("writing the SQL" if number == 1 else f"working on step {number}"))
        reply = models.generate(cfg, prompt + ("\n" + "\n".join(transcript) if transcript else "") + suffix + "\nNext action (JSON only):")
        try:
            action = parse_json(reply)
        except BadRequest as exc:
            _add(steps, {"type": "error", "detail": str(exc)})
            transcript.append("Observation: your reply was not a single JSON object. Reply with JSON only.")
            last_error = str(exc)
            continue
        kind = action_of(action)
        transcript.append(f"Step {number} action: {json.dumps(action, ensure_ascii=False)[:1500]}")

        if kind == "describe":
            names = [str(name) for name in _as_list(action.get("tables"))][:6]
            live.phase("describing", "Reading the columns of " + ", ".join(names))
            found = describe(names)
            _add(steps, {"type": "describe", "tables": names, "found": len(found)})
            transcript.append("Observation:\n" + (catalog.schema_text(found) if found else "None of those tables exist. Use the names listed."))
            continue

        if kind == "sql" and not final_chance:
            sql = str(action.get("sql") or "")
            live.phase("running", str(action.get("purpose") or "Running a query to check the data"), sql)
            try:
                out = execute(sql, PREVIEW_ROWS)
            except BadRequest as exc:
                _add(steps, {"type": "sql", "purpose": str(action.get("purpose") or ""), "sql": sql, "error": str(exc)})
                transcript.append(f"Observation: error: {exc}")
                last_error = str(exc)
                continue
            _add(steps, {"type": "sql", "purpose": str(action.get("purpose") or ""), "sql": sql, "rows": len(out["rows"])})
            transcript.append("Observation:\n" + _rows_text(out["columns"], out["rows"], PREVIEW_ROWS))
            continue

        if kind in ("final", "sql"):
            sql = str(action.get("sql") or "")
            live.phase("running", "Running the final query", sql)
            try:
                result = execute(sql, 0)
            except BadRequest as exc:
                _add(steps, {"type": "final", "sql": sql, "error": str(exc)})
                transcript.append(f"Observation: the final query failed: {exc} Fix it and reply with a corrected final action.")
                last_error = str(exc)
                continue
            chart = action.get("chart") if isinstance(action.get("chart"), dict) else {}
            assumptions = [numfmt.tidy(str(item)) for item in _as_list(action.get("assumptions")) if str(item).strip()][:5]
            _add(steps, {"type": "final", "sql": sql, "rows": len(result["rows"]), "assumptions": assumptions})
            return {"sql": sql, "chart": chart, "assumptions": assumptions, "steps": steps, "result": result}

        said = re.sub(r"\s+", " ", json.dumps(action, ensure_ascii=False))[:160]
        detail = (f"The model chose an action ChartFlow does not know ({kind!r}) and was asked again." if kind
                  else "The model replied without saying what to do next (no action, SQL or tables) and was asked again.")
        _add(steps, {"type": "error", "detail": detail, "reply": said})
        transcript.append(
            'Observation: that reply had no usable action. Reply with exactly one JSON object whose "action" is "describe", "sql" '
            'or "final", as in the examples, with the SQL as one JSON string.'
        )

    raise BadRequest(
        "The model could not produce a working query"
        + (f". The last problem was: {last_error}" if last_error else ".")
        + " Try rephrasing the question, or name the table and columns."
    )



def _add(steps: list[dict], item: dict) -> None:
    steps.append(item)
    live.step(item)


def interpret(cfg: dict, question: str, sql: str, result: dict, chart: dict, assumptions: list[str], context: bool = False) -> dict:
    """The answer in words, written after seeing the result. Returns {narrative, title}."""
    reply = models.generate(
        cfg,
        _INTERPRET.format(
            question=question,
            sql=sql,
            count=len(result["rows"]),
            truncated=" (truncated at the row limit)" if result.get("truncated") else "",
            columns=", ".join(f"{c['name']} ({c['dtype']})" for c in result["columns"]),
            rows=_rows_text(result["columns"], result["rows"], 30, readable=True),
            chart=f"a {chart['type'].replace('_', ' ')} chart ({chart['reason']})",
            assumptions=("Assumptions made: " + "; ".join(assumptions) + "\n") if assumptions else "",
            origin=("The data was given in the request, not read from a data source: call it the data provided, and never mention a data source or a warehouse.\n" if context else ""),
        ),
    )
    data = parse_json(reply)
    narrative = numfmt.tidy(str(data.get("narrative") or "").strip())
    title = numfmt.tidy(str(data.get("title") or "").strip())[:100]
    if not narrative:
        raise BadRequest("The model returned no explanation.")
    return {"narrative": narrative, "title": title}


_ACTIONS = {"describe": "describe", "sql": "sql", "final": "final", "query": "sql", "explore": "sql", "run_sql": "sql",
            "final_query": "final", "answer": "final", "chart": "final", "describe_tables": "describe", "tables": "describe"}


def action_of(reply: dict) -> str:
    """The action a model reply asks for, also when it names it under another key or leaves it out."""
    named = reply.get("action")
    if isinstance(named, dict):
        reply = {**named, **{k: v for k, v in reply.items() if k != "action"}}
        named = named.get("type") or named.get("name")
    for key in ("action", "type", "step", "tool", "name"):
        value = named if key == "action" else reply.get(key)
        if isinstance(value, str) and value.strip().lower() in _ACTIONS:
            return _ACTIONS[value.strip().lower()]
    if isinstance(named, str) and named.strip():
        return named.strip().lower()
    if str(reply.get("sql") or "").strip():
        return "sql" if reply.get("purpose") and reply.get("chart") is None and not reply.get("assumptions") else "final"
    if reply.get("tables"):
        return "describe"
    return ""


def _as_list(value) -> list:
    """Models sometimes send one item, or a number, where a list belongs."""
    if value is None or value == "":
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _history_text(history: list[dict]) -> str:
    if not history:
        return ""
    lines = ["\nEarlier in this chat (the question may refer to it):"]
    for item in history:
        lines.append(f"- Q: {item['question']}\n  SQL: {str(item.get('sql') or '')[:500]}")
    return "\n".join(lines) + "\n"
