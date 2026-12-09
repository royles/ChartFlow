"""Readable numbers for the words around a chart.

Query results carry floating-point noise (194091.65000000029). The explanation shows the number a person would write:
two decimals and thousands separators for amounts, more digits only for very small values.
"""

import re
from decimal import Decimal


def number(value: float | Decimal) -> str:
    """194091.65000000029 -> 194,091.65; 1234567.0 -> 1,234,567; 0.123456 -> 0.1235."""
    value = float(value)
    magnitude = abs(value)
    if magnitude >= 1:
        text = f"{value:,.2f}"
    elif magnitude == 0:
        return "0"
    else:
        text = f"{value:.4g}" if magnitude >= 1e-4 else f"{value:.2e}"
    if "." in text and "e" not in text:
        text = text.rstrip("0").rstrip(".")
        if magnitude >= 1 and "." in text and len(text.split(".")[1]) < 2:
            text = text + "0" * (2 - len(text.split(".")[1]))
    return text


def cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) or isinstance(value, Decimal):
        return number(value)
    return str(value)


_DECIMAL = re.compile(r"(?<![\w.,])(-?\d[\d,]*)\.(\d+)(?![\w.]|,\d)")


def tidy(text: str) -> str:
    """Round the long decimals in a sentence: 55474.74999999998 -> 55,474.75. Whole numbers, years and short decimals stay."""

    def fix(match: re.Match) -> str:
        whole, fraction = match.group(1), match.group(2)
        if len(fraction) <= 2:
            return match.group(0)
        try:
            return number(float(whole.replace(",", "") + "." + fraction))
        except ValueError:
            return match.group(0)

    return _DECIMAL.sub(fix, text or "")
