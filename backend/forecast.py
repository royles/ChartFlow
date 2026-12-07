"""Short-range forecasts of a regular time series, with prediction intervals.

Exponential smoothing (Holt's damped trend, or additive Holt-Winters when there are at least two full seasons), fitted by a small grid
search on one-step-ahead error. Pure Python: the series in a chart are small.
"""

import calendar
import datetime as dt
import math
import statistics

MIN_POINTS = 6
MAX_HORIZON = 60
Z80, Z95 = 1.2816, 1.96

# (name, typical gap in days, season length, default horizon, plural label)
GRAINS = [
    ("day", 1, 7, 14, "days"),
    ("week", 7, 52, 12, "weeks"),
    ("month", 30.4, 12, 12, "months"),
    ("quarter", 91.3, 4, 8, "quarters"),
    ("year", 365.25, 0, 3, "years"),
]


def parse(value) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def grain_of(dates: list[dt.datetime]) -> tuple | None:
    """The regular step between dates, or None when they are uneven."""
    if len(dates) < 2:
        return None
    gaps = [(b - a).total_seconds() / 86400 for a, b in zip(dates, dates[1:])]
    typical = statistics.median(gaps)
    for grain in GRAINS:
        if abs(typical - grain[1]) <= grain[1] * 0.12:
            uneven = sum(1 for gap in gaps if abs(gap - typical) > grain[1] * 0.12 + 0.01)
            return grain if uneven <= max(1, len(gaps) // 10) else None
    return None


def _add_months(moment: dt.datetime, months: int) -> dt.datetime:
    month = moment.month - 1 + months
    year, month = moment.year + month // 12, month % 12 + 1
    return moment.replace(year=year, month=month, day=min(moment.day, calendar.monthrange(year, month)[1]))


def step(moment: dt.datetime, grain: tuple, count: int = 1) -> dt.datetime:
    name = grain[0]
    if name == "day":
        return moment + dt.timedelta(days=count)
    if name == "week":
        return moment + dt.timedelta(weeks=count)
    if name == "month":
        return _add_months(moment, count)
    if name == "quarter":
        return _add_months(moment, 3 * count)
    return _add_months(moment, 12 * count)


def like(sample: str, moment: dt.datetime) -> str:
    """`moment` written the way `sample` was."""
    text = str(sample)
    if len(text) == 10:
        return moment.date().isoformat()
    if len(text) == 7:
        return moment.strftime("%Y-%m")
    return moment.isoformat(sep="T" if "T" in text else " ", timespec="seconds")


def _holt(values, alpha, beta, phi, horizon):
    level, trend = values[0], values[1] - values[0]
    errors = []
    for value in values[1:]:
        guess = level + phi * trend
        errors.append(value - guess)
        new_level = alpha * value + (1 - alpha) * guess
        trend = beta * (new_level - level) + (1 - beta) * phi * trend
        level = new_level
    ahead, damp = [], 0.0
    for h in range(1, horizon + 1):
        damp += phi ** h
        ahead.append(level + damp * trend)
    return errors, ahead


def _holt_winters(values, m, alpha, beta, gamma, phi, horizon):
    first, second = values[:m], values[m:2 * m]
    level = sum(first) / m
    trend = (sum(second) - sum(first)) / (m * m)
    season = [value - level for value in first]
    errors = []
    for index in range(m, len(values)):
        value, s = values[index], season[index % m]
        guess = level + phi * trend + s
        errors.append(value - guess)
        new_level = alpha * (value - s) + (1 - alpha) * (level + phi * trend)
        trend = beta * (new_level - level) + (1 - beta) * phi * trend
        season[index % m] = gamma * (value - new_level) + (1 - gamma) * s
        level = new_level
    ahead, damp, n = [], 0.0, len(values)
    for h in range(1, horizon + 1):
        damp += phi ** h
        ahead.append(level + damp * trend + season[(n + h - 1) % m])
    return errors, ahead


def _sse(errors):
    return sum(error * error for error in errors)


def forecast(values: list[float], grain: tuple, horizon: int) -> dict:
    """Point forecasts and 80% / 95% intervals for the next `horizon` steps."""
    n, m = len(values), grain[2]
    seasonal = bool(m) and n >= 2 * m
    best = None
    alphas, betas, gammas = (0.1, 0.2, 0.3, 0.5, 0.7, 0.9), (0.01, 0.05, 0.1, 0.2, 0.3), (0.05, 0.1, 0.2, 0.3)
    for alpha in alphas:
        for beta in betas:
            for gamma in gammas if seasonal else (0.0,):
                if seasonal:
                    errors, ahead = _holt_winters(values, m, alpha, beta, gamma, 0.98, horizon)
                else:
                    errors, ahead = _holt(values, alpha, beta, 0.9, horizon)
                score = _sse(errors[1:] if not seasonal else errors)
                if best is None or score < best[0]:
                    best = (score, errors, ahead, alpha, beta, gamma)
    _, errors, ahead, alpha, beta, gamma = best
    used = errors[1:] if not seasonal and len(errors) > 2 else errors
    sigma = math.sqrt(_sse(used) / max(1, len(used) - 2)) if used else 0.0
    floor = 0.0 if min(values) >= 0 else None
    points = []
    for h, value in enumerate(ahead, start=1):
        # Variance of an h-step forecast for additive-error exponential smoothing with trend.
        spread = sigma * math.sqrt(1 + (h - 1) * (alpha ** 2 + alpha * beta * h + beta ** 2 * h * (2 * h - 1) / 6))
        band = [value - Z95 * spread, value - Z80 * spread, value + Z80 * spread, value + Z95 * spread]
        if floor is not None:
            value = max(floor, value)
            band = [max(floor, item) for item in band]
        points.append({"value": value, "lo95": band[0], "lo80": band[1], "hi80": band[2], "hi95": band[3]})
    cycle = "weekly" if grain[0] == "day" else "yearly"
    method = f"Holt-Winters with a {cycle} season" if seasonal else "Holt's damped trend"
    return {"points": points, "method": method, "sigma": sigma}


def default_horizon(grain: tuple, points: int) -> int:
    return max(1, min(grain[3], points // 2, MAX_HORIZON))
