"""Describe the shape of a query result so the right chart can be chosen.

Each column gets a role the chart chooser understands:

- temporal: dates, timestamps, or text that is consistently an ISO date
- ordinal_time: whole numbers named like a part of a date (year, month, quarter, week...)
- quantitative: numbers to measure and aggregate
- nominal: categories (text, booleans, and identifiers with few distinct values)
- identifier: a key that is unique per row; useful for lookup but not for plotting
"""

import datetime as dt
import decimal
import re

_ISO = re.compile(r"^\d{4}-\d{2}(-\d{2})?([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$")
_TIME_PART = re.compile(
    r"^(year|yr|month|mth|mon|quarter|qtr|week|wk|day|hour|weekday|dow|day_of_week|fiscal_year|fiscal_quarter|fy|"
    r"\w+_(year|month|quarter|week|day|hour))$",
    re.IGNORECASE,
)
_ID_NAME = re.compile(r"(^id$|_id$|_key$|^key$|_uuid$|^uuid$|_sk$)", re.IGNORECASE)


def dtype_of(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, (float, decimal.Decimal)):
        return "float"
    if isinstance(value, dt.datetime):
        return "datetime"
    if isinstance(value, dt.date):
        return "date"
    return "string"


def column_dtype(values) -> str:
    """The most specific type shared by the non-null values."""
    seen = {dtype_of(value) for value in values if value is not None}
    seen.discard(None)
    if not seen:
        return "string"
    if seen == {"integer", "float"}:
        return "float"
    if len(seen) == 1:
        return next(iter(seen))
    return "string"


def jsonable(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return None if value != value or value in (float("inf"), float("-inf")) else value
    if isinstance(value, decimal.Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ") if value.microsecond == 0 else value.isoformat(sep=" ", timespec="milliseconds")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return str(value)


def profile(columns: list[dict], rows: list[list]) -> list[dict]:
    """Add a role and summary statistics to every column. `rows` holds JSON-safe values."""
    total = len(rows)
    out = []
    for index, column in enumerate(columns):
        name, dtype = column["name"], column.get("dtype", "string")
        values = [row[index] for row in rows]
        present = [value for value in values if value is not None]
        distinct = len(set(present))
        info = {
            "name": name,
            "dtype": dtype,
            "nulls": total - len(present),
            "distinct": distinct,
            "sample": present[:3],
        }
        if dtype in ("integer", "float"):
            info["min"], info["max"] = (min(present), max(present)) if present else (None, None)
        if dtype == "string" and present:
            info["avg_length"] = round(sum(len(str(value)) for value in present) / len(present), 1)
            if all(_ISO.match(str(value)) for value in present) and distinct > 1:
                dtype = info["dtype"] = "date_string"
        info["role"] = _role(name, dtype, distinct, total, present)
        out.append(info)
    return out


def _role(name: str, dtype: str, distinct: int, total: int, present: list) -> str:
    if dtype in ("date", "datetime", "date_string"):
        return "temporal"
    if dtype == "boolean":
        return "nominal"
    if dtype in ("integer", "float"):
        if dtype == "integer" and _TIME_PART.match(name):
            return "ordinal_time"
        if dtype == "integer" and _ID_NAME.search(name) and total > 1:
            return "identifier" if distinct >= max(2, int(total * 0.95)) else "nominal"
        return "quantitative"
    if _ID_NAME.search(name) and total > 1 and distinct >= max(2, int(total * 0.95)):
        return "identifier"
    return "nominal"


def safe_keys(names: list[str]) -> list[str]:
    """Field names Vega-Lite can use: no dots or brackets, and unique."""
    keys: list[str] = []
    for name in names:
        key = re.sub(r"[.\[\]\\']", "_", str(name)) or "column"
        base, count = key, 1
        while key in keys:
            count += 1
            key = f"{base}_{count}"
        keys.append(key)
    return keys
