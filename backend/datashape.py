"""Describe the shape of a query result so the right chart can be chosen.

Each column gets a role the chart chooser understands:

- temporal: dates, timestamps, or text that is consistently an ISO date
- ordinal_time: whole numbers named like a part of a date (year, month, quarter, week...), or period labels
  such as 2024-Q3, Q3 2024, 2024-W05, Jan 2024, March or Monday, which carry their chronological order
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
_MONTHS = {name: i for i, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"),
     ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december")], start=1)
    for name in names}
_DAYS = {name: i for i, names in enumerate(
    [("mon", "monday"), ("tue", "tues", "tuesday"), ("wed", "wednesday"), ("thu", "thur", "thurs", "thursday"),
     ("fri", "friday"), ("sat", "saturday"), ("sun", "sunday")], start=1)
    for name in names}
_YEAR = r"(?:fy\s?)?(\d{4}|\d{2})"
_PERIODS = [
    # (kind, pattern, which groups are (year, part))
    ("quarter", re.compile(rf"^{_YEAR}\s*[-/ ]?\s*q([1-4])$", re.I), (1, 2)),
    ("quarter", re.compile(rf"^q([1-4])\s*[-/ ]?\s*{_YEAR}$", re.I), (2, 1)),
    ("half", re.compile(rf"^{_YEAR}\s*[-/ ]?\s*h([12])$", re.I), (1, 2)),
    ("half", re.compile(rf"^h([12])\s*[-/ ]?\s*{_YEAR}$", re.I), (2, 1)),
    ("week", re.compile(rf"^{_YEAR}\s*[-/ ]?\s*w(\d{{1,2}})$", re.I), (1, 2)),
    ("week", re.compile(rf"^w(?:eek)?\s*(\d{{1,2}})\s*[-/ ]?\s*{_YEAR}$", re.I), (2, 1)),
    ("month", re.compile(r"^(\d{4})[-/](\d{1,2})$"), (1, 2)),
    ("month", re.compile(r"^(\d{1,2})[-/](\d{4})$"), (2, 1)),
    ("month", re.compile(rf"^([a-z]{{3,9}})\.?\s*[-/ ']?\s*{_YEAR}$", re.I), (2, 1)),
    ("month", re.compile(rf"^{_YEAR}\s*[-/ ]?\s*([a-z]{{3,9}})$", re.I), (1, 2)),
    ("quarter", re.compile(r"^q([1-4])$", re.I), (None, 1)),
    ("half", re.compile(r"^h([12])$", re.I), (None, 1)),
    ("month", re.compile(r"^([a-z]{3,9})\.?$", re.I), (None, 1)),
    ("weekday", re.compile(r"^([a-z]{3,9})\.?$", re.I), (None, 1)),
    ("year", re.compile(r"^fy\s?(\d{4}|\d{2})$", re.I), (1, None)),
]


def _year(text: str | None) -> int:
    if not text:
        return 0
    value = int(text)
    return value + 2000 if value < 100 else value


def period_key(value) -> tuple[str, int, int] | None:
    """(kind, year, position) for a period label, so labels sort in time order rather than alphabetically."""
    text = str(value).strip()
    for kind, pattern, (year_group, part_group) in _PERIODS:
        found = pattern.match(text)
        if not found:
            continue
        part = found.group(part_group) if part_group else "0"
        if kind == "month" and not part.isdigit():
            number = _MONTHS.get(part.lower())
        elif kind == "weekday":
            number = _DAYS.get(part.lower())
        else:
            number = int(part)
        limits = {"month": 12, "week": 53, "quarter": 4, "half": 2, "weekday": 7, "year": 0}
        if number is None or (limits[kind] and not 1 <= number <= limits[kind]):
            continue
        return kind, _year(found.group(year_group) if year_group else None), number
    return None


def period_order(values) -> list | None:
    """The distinct values in time order when every one is the same kind of period label, else None."""
    keys = {}
    for value in values:
        if value is None:
            continue
        key = period_key(value)
        if key is None:
            return None
        keys[value] = key
    if len(keys) < 2 or len({key[0] for key in keys.values()}) != 1:
        return None
    return sorted(keys, key=lambda value: keys[value][1:])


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
            else:
                order = period_order(present)
                if order is not None:
                    dtype = info["dtype"] = "period"
                    info["order"] = order
        info["role"] = _role(name, dtype, distinct, total, present)
        out.append(info)
    return out


def _role(name: str, dtype: str, distinct: int, total: int, present: list) -> str:
    if dtype in ("date", "datetime", "date_string"):
        return "temporal"
    if dtype == "period":
        return "ordinal_time"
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
