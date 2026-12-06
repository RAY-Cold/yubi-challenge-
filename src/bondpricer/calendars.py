"""Business-day calendars and business-day adjustment conventions."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum


class BDC(str, Enum):
    """Business-day convention (ISDA 2006, section 4.12)."""

    UNADJUSTED = "UNADJUSTED"
    FOLLOWING = "FOLLOWING"
    MODIFIED_FOLLOWING = "MODIFIED_FOLLOWING"
    PRECEDING = "PRECEDING"
    MODIFIED_PRECEDING = "MODIFIED_PRECEDING"

    @classmethod
    def parse(cls, value: str | "BDC") -> "BDC":
        if isinstance(value, BDC):
            return value
        key = str(value).strip().upper().replace(" ", "_").replace("-", "_")
        try:
            return cls(key)
        except ValueError as exc:
            raise ValueError(f"unsupported business-day convention: {value!r}") from exc


class CalendarError(ValueError):
    pass


_MAX_SCAN = 366  # a calendar with no business day in a year is a data error


@dataclass(frozen=True)
class BusinessCalendar:
    name: str = "WEEKENDS"
    holidays: frozenset[date] = field(default_factory=frozenset)
    weekend: frozenset[int] = frozenset({5, 6})  # Saturday, Sunday

    def is_business_day(self, d: date) -> bool:
        return d.weekday() not in self.weekend and d not in self.holidays

    def _roll(self, d: date, step: int) -> date:
        for _ in range(_MAX_SCAN):
            if self.is_business_day(d):
                return d
            d += timedelta(days=step)
        raise CalendarError(f"calendar {self.name!r} has no business day near {d}")

    def adjust(self, d: date, bdc: BDC) -> date:
        if bdc is BDC.UNADJUSTED:
            return d
        if bdc is BDC.FOLLOWING:
            return self._roll(d, 1)
        if bdc is BDC.PRECEDING:
            return self._roll(d, -1)
        if bdc is BDC.MODIFIED_FOLLOWING:
            out = self._roll(d, 1)
            return out if out.month == d.month else self._roll(d, -1)
        if bdc is BDC.MODIFIED_PRECEDING:
            out = self._roll(d, -1)
            return out if out.month == d.month else self._roll(d, 1)
        raise CalendarError(f"unhandled convention {bdc}")  # pragma: no cover

    def add_business_days(self, d: date, n: int) -> date:
        """T+n settlement: move ``n`` business days forward from ``d``."""
        if n < 0:
            raise CalendarError("settlement lag must be non-negative")
        cur = d
        moved = 0
        scanned = 0
        while moved < n:
            cur += timedelta(days=1)
            scanned += 1
            if scanned > _MAX_SCAN * max(1, n):
                raise CalendarError(f"calendar {self.name!r} has no business days")
            if self.is_business_day(cur):
                moved += 1
        return cur


def _fixed_date_holidays(first_year: int, last_year: int, month_days: tuple[tuple[int, int], ...]) -> frozenset[date]:
    return frozenset(date(y, m, d) for y in range(first_year, last_year + 1) for m, d in month_days)


# Rule-generated *illustrative* Indian calendar: fixed-date national holidays only
# (Republic Day, Independence Day, Gandhi Jayanti, Christmas). Lunar-calendar
# holidays vary by year and must be supplied as data via "holidays" in a term sheet.
_IN_FIXED = ((1, 26), (8, 15), (10, 2), (12, 25))

CALENDARS: dict[str, BusinessCalendar] = {
    "WEEKENDS": BusinessCalendar("WEEKENDS"),
    "IN": BusinessCalendar("IN", _fixed_date_holidays(1990, 2080, _IN_FIXED)),
    "NONE": BusinessCalendar("NONE", frozenset(), frozenset()),
}


def get_calendar(name: str = "WEEKENDS", extra_holidays: frozenset[date] = frozenset()) -> BusinessCalendar:
    key = (name or "WEEKENDS").upper()
    if key not in CALENDARS:
        raise CalendarError(f"unknown calendar {name!r}; known: {sorted(CALENDARS)}")
    base = CALENDARS[key]
    if not extra_holidays:
        return base
    return BusinessCalendar(f"{base.name}+custom", base.holidays | extra_holidays, base.weekend)
