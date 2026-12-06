"""Calendar-date arithmetic helpers (pure, allocation-free, no external deps)."""

from __future__ import annotations

from datetime import date
from functools import lru_cache

_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def days_in_month(year: int, month: int) -> int:
    # table lookup: ~5x faster than calendar.monthrange (which also computes a weekday)
    return 29 if month == 2 and is_leap(year) else _DAYS[month - 1]


def is_eom(d: date) -> bool:
    return d.day == days_in_month(d.year, d.month)


@lru_cache(maxsize=1 << 16)
def add_months(d: date, months: int, eom: bool = False) -> date:
    """Shift ``d`` by ``months`` calendar months.

    Days that do not exist in the target month are clamped to its last day
    (31-Jan + 1M = 28/29-Feb). With ``eom=True`` and ``d`` on a month end the
    result is pinned to the target month end (28-Feb + 1M = 31-Mar).

    Pure function -> memoised: schedules and ICMA grids hit the same
    (anchor, k*step) pairs over and over.

    Always shift from a fixed anchor (``add_months(anchor, k*step)``) rather than
    iterating ``add_months(prev, step)`` - iteration drifts (31 -> 30 -> 28 ...).
    """
    y, m0 = divmod(d.month - 1 + months, 12)
    y += d.year
    m = m0 + 1
    last = days_in_month(y, m)
    if eom and is_eom(d):
        return date(y, m, last)
    return date(y, m, min(d.day, last))


def parse_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:  # pragma: no cover - message passthrough
        raise ValueError(f"invalid ISO date: {value!r}") from exc
