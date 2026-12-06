"""Day-count conventions, computed as exact rationals (``fractions.Fraction``).

Every year fraction is a ratio of integers (days / basis), so we keep it exact
and only convert to binary floating point at the discounting step. This makes
coupon amounts and accrued interest exact and platform independent.

Implemented conventions (ISDA 2006 Definitions, section 4.16, and ICMA Rule 251):

* ``ACT/360``, ``ACT/365F``
* ``ACT/ACT ISDA``   - split by calendar year (365 / 366 basis)
* ``ACT/ACT ICMA``   - days / (frequency * days in the reference period); stub
                       periods are measured against notional regular periods
* ``30/360``         - "Bond Basis" (ISDA 4.16(f))
* ``30E/360``        - "Eurobond Basis" (ISDA 4.16(g))
* ``30E/360 ISDA``   - (ISDA 4.16(h)), needs the maturity date for the Feb rule
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from fractions import Fraction

from .dates import add_months, is_eom, is_leap


class DayCount(str, Enum):
    ACT_360 = "ACT/360"
    ACT_365F = "ACT/365F"
    ACT_ACT_ISDA = "ACT/ACT ISDA"
    ACT_ACT_ICMA = "ACT/ACT ICMA"
    THIRTY_360 = "30/360"
    THIRTY_E_360 = "30E/360"
    THIRTY_E_360_ISDA = "30E/360 ISDA"

    @classmethod
    def parse(cls, value: str | "DayCount") -> "DayCount":
        if isinstance(value, DayCount):
            return value
        key = str(value).strip().upper().replace("_", " ").replace("-", "/")
        key = " ".join(key.split())
        if key in _ALIASES:
            return _ALIASES[key]
        raise ValueError(f"unsupported day-count convention: {value!r}")

    @property
    def is_thirty(self) -> bool:
        return self in (DayCount.THIRTY_360, DayCount.THIRTY_E_360, DayCount.THIRTY_E_360_ISDA)


_ALIASES = {
    "ACT/360": DayCount.ACT_360,
    "A/360": DayCount.ACT_360,
    "ACT/365F": DayCount.ACT_365F,
    "ACT/365 F": DayCount.ACT_365F,
    "ACT/365 FIXED": DayCount.ACT_365F,
    "ACT/365": DayCount.ACT_365F,
    "ACT/ACT ISDA": DayCount.ACT_ACT_ISDA,
    "ACT/ACT": DayCount.ACT_ACT_ICMA,
    "ACT/ACT ICMA": DayCount.ACT_ACT_ICMA,
    "ACT/ACT ISMA": DayCount.ACT_ACT_ICMA,
    "30/360": DayCount.THIRTY_360,
    "30/360 BOND BASIS": DayCount.THIRTY_360,
    "30/360 US": DayCount.THIRTY_360,
    "30E/360": DayCount.THIRTY_E_360,
    "30E/360 ISDA": DayCount.THIRTY_E_360_ISDA,
}


class DayCountError(ValueError):
    pass


def _thirty_days(dc: DayCount, d1: date, d2: date, maturity: date | None) -> int:
    y1, m1, dd1 = d1.year, d1.month, d1.day
    y2, m2, dd2 = d2.year, d2.month, d2.day
    if dc is DayCount.THIRTY_360:
        if dd1 == 31:
            dd1 = 30
        if dd2 == 31 and dd1 == 30:
            dd2 = 30
    elif dc is DayCount.THIRTY_E_360:
        dd1 = min(dd1, 30)
        dd2 = min(dd2, 30)
    else:  # 30E/360 ISDA
        if is_eom(d1):
            dd1 = 30
        if is_eom(d2) and not (maturity is not None and d2 == maturity and m2 == 2):
            dd2 = 30
    return 360 * (y2 - y1) + 30 * (m2 - m1) + (dd2 - dd1)


def _act_act_isda(d1: date, d2: date) -> Fraction:
    total = Fraction(0)
    cur = d1
    while cur.year < d2.year:
        nxt = date(cur.year + 1, 1, 1)
        total += Fraction((nxt - cur).days, 366 if is_leap(cur.year) else 365)
        cur = nxt
    total += Fraction((d2 - cur).days, 366 if is_leap(d2.year) else 365)
    return total


def _overlap_days(a1: date, a2: date, b1: date, b2: date) -> int:
    lo = max(a1, b1)
    hi = min(a2, b2)
    return max(0, (hi - lo).days)


def _months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + (b.month - a.month)


def icma_fraction(
    d1: date,
    d2: date,
    *,
    period_start: date,
    period_end: date,
    frequency: int,
    backward: bool = True,
    eom: bool = False,
    anchor: date | None = None,
) -> Fraction:
    """ACT/ACT ICMA year fraction of ``[d1, d2]``.

    ``[d1, d2]`` is tiled with *notional regular periods* taken from the bond's
    regular coupon grid, ``anchor - k*step`` (backward, anchor = maturity) or
    ``anchor + k*step`` (forward, anchor = issue date). Each tile contributes
    ``days / (frequency * tile_days)``, so regular periods count exactly
    ``1/frequency`` and short/long stubs are measured against the notional
    periods they overlap (ICMA Rule 251). If no anchor is given, the period's
    regular end (backward) or start (forward) is used.

    The grid must come from the schedule's anchor, not from each period end:
    a clamped date such as 28-Feb (from a 29th-of-month maturity) is not a
    valid anchor for the previous notional period.
    """
    if frequency <= 0 or 12 % frequency:
        raise DayCountError("ACT/ACT ICMA requires a coupon frequency in {1,2,3,4,6,12}")
    if d2 < d1:
        raise DayCountError(f"end date {d2} before start date {d1}")
    if d1 == d2:
        return Fraction(0)
    step = 12 // frequency
    sign = -1 if backward else 1
    if anchor is None:
        anchor = period_end if backward else period_start

    def grid(k: int) -> date:
        return add_months(anchor, sign * step * k, eom)

    total = Fraction(0)
    if backward:
        # grid(k) decreases with k; start at the smallest grid point >= d2
        k = _months_between(d2, anchor) // step
        while grid(k) < d2:
            k -= 1
        while grid(k + 1) >= d2:
            k += 1
        hi = grid(k)
        while True:
            k += 1
            lo = grid(k)
            n = _overlap_days(d1, d2, lo, hi)
            if n:
                total += Fraction(n, frequency * (hi - lo).days)
            if lo <= d1:
                break
            hi = lo
    else:
        # grid(k) increases with k; start at the largest grid point <= d1
        k = _months_between(anchor, d1) // step
        while grid(k) > d1:
            k -= 1
        while grid(k + 1) <= d1:
            k += 1
        lo = grid(k)
        while True:
            k += 1
            hi = grid(k)
            n = _overlap_days(d1, d2, lo, hi)
            if n:
                total += Fraction(n, frequency * (hi - lo).days)
            if hi >= d2:
                break
            lo = hi
    return total


def year_fraction(
    dc: DayCount,
    d1: date,
    d2: date,
    *,
    period_start: date | None = None,
    period_end: date | None = None,
    frequency: int | None = None,
    backward: bool = True,
    eom: bool = False,
    maturity: date | None = None,
    anchor: date | None = None,
) -> Fraction:
    """Exact year fraction between ``d1`` and ``d2`` (``d1 <= d2``)."""
    if d2 < d1:
        raise DayCountError(f"end date {d2} before start date {d1}")
    if dc is DayCount.ACT_360:
        return Fraction((d2 - d1).days, 360)
    if dc is DayCount.ACT_365F:
        return Fraction((d2 - d1).days, 365)
    if dc is DayCount.ACT_ACT_ISDA:
        return _act_act_isda(d1, d2)
    if dc is DayCount.ACT_ACT_ICMA:
        if period_start is None or period_end is None or not frequency:
            raise DayCountError("ACT/ACT ICMA needs the coupon period and frequency")
        return icma_fraction(
            d1, d2, period_start=period_start, period_end=period_end,
            frequency=frequency, backward=backward, eom=eom, anchor=anchor,
        )
    if dc.is_thirty:
        return Fraction(_thirty_days(dc, d1, d2, maturity), 360)
    raise DayCountError(f"unhandled convention {dc}")  # pragma: no cover
