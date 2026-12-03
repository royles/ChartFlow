"""What differs between the SQL dialects the app writes: Trino and Impala.

DuckDB is only the bundled sample warehouse; it is not a target for generated
SQL beyond that sample.

Each rule is guidance for whoever writes the SQL (the built-in LLM, or an
external agent over MCP). The SQL guard enforces the safety rules separately.
"""

import re

DIALECTS = {
    "trino": {
        "label": "Trino",
        "sqlglot": "trino",
        "quote": '"',
        "rules": [
            'Quote identifiers with double quotes ("Order Date"); quote string literals with single quotes.',
            'Reference tables as "schema"."table" or "catalog"."schema"."table" exactly as listed in the catalog.',
            "Truncate dates with date_trunc('month', ts_or_date). Format with date_format(ts, '%Y-%m') or format_datetime(ts, 'yyyy-MM').",
            "Date arithmetic: date_add('day', 7, d), date_diff('day', d1, d2), current_date, now(). Intervals: INTERVAL '7' DAY.",
            "Cast with CAST(x AS DOUBLE) or try_cast(x AS DOUBLE). Integer division truncates, so cast to DOUBLE before dividing.",
            "Use approx_distinct(x) for fast distinct counts on large tables, count_if(cond) for conditional counts, if(cond, a, b) for simple branches.",
            "ILIKE and QUALIFY are not supported: use lower(col) LIKE '%x%' and a subquery with row_number().",
            "Strings concatenate with ||. Arrays and maps exist, but prefer flat columns for charts.",
            "Text columns holding dates or numbers often contain bad values. Parse them with try(date_parse(col, fmt)) or try_cast(col AS DATE), never bare date_parse or CAST, and check the real format with a sample of distinct values first.",
            "Put ORDER BY and LIMIT last. Top-N: ORDER BY metric DESC LIMIT n.",
        ],
    },
    "impala": {
        "label": "Impala",
        "sqlglot": "hive",
        "quote": "`",
        "rules": [
            "Quote identifiers with backticks (`Order Date`); quote string literals with single quotes.",
            "Reference tables as `database`.`table` exactly as listed in the catalog.",
            "Truncate timestamps with trunc(ts, 'MM') (months), trunc(ts, 'Q'), trunc(ts, 'YEAR'), or date_trunc('MONTH', ts). Use to_date(ts) for a day.",
            "Parts of a date: year(ts), month(ts), day(ts), dayofweek(ts), weekofyear(ts). Format with from_timestamp(ts, 'yyyy-MM').",
            "Date arithmetic: date_add(ts, 7), date_sub(ts, 7), datediff(d1, d2), months_add(ts, 1), now(), current_timestamp().",
            "Cast with CAST(x AS DOUBLE). Integer / integer already returns a DOUBLE, use div() for integer division.",
            "Use ndv(x) for fast distinct counts on large tables, zeroifnull(x) and coalesce(a, b) for nulls, if(cond, a, b) or CASE for branches.",
            "QUALIFY and the FILTER clause are not supported: use a subquery with row_number() and CASE WHEN inside the aggregate.",
            "Strings concatenate with concat(a, b) or ||. Use regexp_like(col, 'pattern') or ILIKE for text search.",
            "Text columns holding dates often contain bad values: CAST and to_timestamp(col, fmt) give NULL for them. Check the real format with a sample of distinct values first.",
            "Put ORDER BY and LIMIT last. Top-N: ORDER BY metric DESC LIMIT n.",
        ],
    },
    "duckdb": {
        "label": "DuckDB (sample warehouse)",
        "sqlglot": "duckdb",
        "quote": '"',
        "rules": [
            'Quote identifiers with double quotes; reference tables as "schema"."table".',
            "Truncate dates with date_trunc('month', d). Format with strftime(d, '%Y-%m').",
            "Date arithmetic: d + INTERVAL 7 DAY, date_diff('day', d1, d2), current_date.",
            "Text columns holding dates often contain bad values: use try_strptime(col, fmt) or TRY_CAST, not strptime or CAST.",
            "Put ORDER BY and LIMIT last.",
        ],
    },
}


def get(dialect: str) -> dict:
    return DIALECTS.get(dialect, DIALECTS["trino"])


def quote(identifier: str, dialect: str) -> str:
    mark = get(dialect)["quote"]
    return f"{mark}{identifier.replace(mark, mark * 2)}{mark}"


def qualified(dialect: str, *parts: str) -> str:
    return ".".join(quote(part, dialect) for part in parts if part)


_SAFE = re.compile(r"^[A-Za-z0-9_\-\.\$ ]+$")


def safe_identifier(value: str) -> bool:
    """Names read from the warehouse are quoted anyway; this rejects anything that is not a plain name."""
    return bool(value) and bool(_SAFE.match(value)) and len(value) <= 200


def rules_text(dialect: str) -> str:
    info = get(dialect)
    return f"{info['label']} SQL rules:\n" + "\n".join(f"- {rule}" for rule in info["rules"])
