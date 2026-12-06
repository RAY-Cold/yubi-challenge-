"""Coupon schedule generation (regular periods, short/long stubs, EOM rule)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum

from .calendars import BDC, BusinessCalendar
from .dates import add_months


class Stub(str, Enum):
    SHORT_FIRST = "SHORT_FIRST"
    LONG_FIRST = "LONG_FIRST"
    SHORT_LAST = "SHORT_LAST"
    LONG_LAST = "LONG_LAST"

    @classmethod
    def parse(cls, value: str | "Stub") -> "Stub":
        if isinstance(value, Stub):
            return value
        try:
            return cls(str(value).strip().upper().replace(" ", "_"))
        except ValueError as exc:
            raise ValueError(f"unsupported stub type: {value!r}") from exc

    @property
    def backward(self) -> bool:
        return self in (Stub.SHORT_FIRST, Stub.LONG_FIRST)


VALID_FREQUENCIES = (1, 2, 4, 12)


class ScheduleError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Period:
    index: int
    accrual_start: date      # unadjusted
    accrual_end: date        # unadjusted (coupon date)
    payment_date: date       # business-day adjusted
    is_stub: bool
    backward: bool           # regular anchor is accrual_end (True) or accrual_start (False)


def generate_schedule(
    effective: date,
    maturity: date,
    frequency: int,
    *,
    calendar: BusinessCalendar,
    bdc: BDC = BDC.FOLLOWING,
    stub: Stub = Stub.SHORT_FIRST,
    eom: bool = False,
    first_coupon: date | None = None,
) -> tuple[Period, ...]:
    """Build the unadjusted accrual schedule and adjusted payment dates.

    * Backward generation (``*_FIRST`` stubs, market default) rolls from maturity.
    * Forward generation (``*_LAST`` stubs) rolls from the effective date.
    * ``first_coupon`` pins the first coupon date; the remaining dates must lie
      on the regular grid rolled back from maturity.
    * Grid dates are always produced as ``anchor +/- k*step`` (never iteratively)
      so that day-of-month never drifts (31 -> 30 -> 28 ...).
    """
    if maturity <= effective:
        raise ScheduleError(f"maturity {maturity} must be after effective date {effective}")
    if frequency not in VALID_FREQUENCIES:
        raise ScheduleError(f"coupon frequency must be one of {VALID_FREQUENCIES}, got {frequency}")
    step = 12 // frequency

    if first_coupon is not None:
        if not (effective < first_coupon <= maturity):
            raise ScheduleError("first_coupon_date must lie in (issue_date, maturity_date]")
        dates = [maturity]
        k = 1
        while dates[-1] > first_coupon:
            dates.append(add_months(maturity, -step * k, eom))
            k += 1
        if dates[-1] != first_coupon:
            raise ScheduleError(
                f"first_coupon_date {first_coupon} is not on the regular grid rolled back from {maturity}"
            )
        dates.reverse()
        bounds = [effective, *dates]
        backward = True
        first_is_stub = add_months(first_coupon, -step, eom) != effective
        last_is_stub = False
    elif stub.backward:
        regs = [maturity]
        k = 1
        while True:
            d = add_months(maturity, -step * k, eom)
            if d <= effective:
                break
            regs.append(d)
            k += 1
        regs.reverse()
        first_is_stub = add_months(maturity, -step * len(regs), eom) != effective
        if stub is Stub.LONG_FIRST and first_is_stub and len(regs) >= 2:
            regs = regs[1:]
        bounds = [effective, *regs]
        backward = True
        last_is_stub = False
    else:
        regs = [effective]
        k = 1
        while True:
            d = add_months(effective, step * k, eom)
            if d >= maturity:
                break
            regs.append(d)
            k += 1
        last_is_stub = add_months(effective, step * len(regs), eom) != maturity
        if stub is Stub.LONG_LAST and last_is_stub and len(regs) >= 2:
            regs = regs[:-1]
        bounds = [*regs, maturity]
        backward = False
        first_is_stub = False

    periods: list[Period] = []
    n = len(bounds) - 1
    for i in range(n):
        s, e = bounds[i], bounds[i + 1]
        if e <= s:
            raise ScheduleError(f"non-increasing schedule dates {s} -> {e}")
        is_stub = (i == 0 and first_is_stub) or (i == n - 1 and last_is_stub)
        periods.append(Period(i, s, e, calendar.adjust(e, bdc), is_stub, backward))
    # payment dates must be non-decreasing after adjustment (e.g. monthly + long holiday)
    for a, b in zip(periods, periods[1:]):
        if b.payment_date < a.payment_date:
            raise ScheduleError("business-day adjustment produced out-of-order payment dates")
    return tuple(periods)
