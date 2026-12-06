"""Term-sheet model, validation and exact cash-flow generation."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import cached_property
from typing import Any, Mapping

from .calendars import BDC, BusinessCalendar, get_calendar
from .dates import is_eom, parse_date
from .daycount import DayCount, icma_fraction, year_fraction
from .schedule import Period, Stub, generate_schedule

ZERO = Fraction(0)
HUNDRED = Fraction(100)


class TermSheetError(ValueError):
    """Raised for any invalid / inconsistent term sheet."""


def to_fraction(value: Any, name: str) -> Fraction:
    """Parse numbers via their *decimal string* so 0.1 becomes exactly 1/10."""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        raise TermSheetError(f"{name} must be numeric")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise TermSheetError(f"{name} must be numeric, got {value!r}") from exc
    if not dec.is_finite():
        raise TermSheetError(f"{name} must be finite")
    return Fraction(dec)


@dataclass(frozen=True, slots=True)
class CashFlow:
    period: Period
    coupon: Fraction        # per 100 original face
    principal: Fraction     # per 100 original face
    outstanding: Fraction   # fraction of original face outstanding during the period

    @property
    def total(self) -> Fraction:
        return self.coupon + self.principal


@dataclass(frozen=True)
class Bond:
    bond_id: str
    issue_date: date
    maturity_date: date
    coupon_rate: Fraction                  # annual, as a decimal (7.25% -> 29/400)
    frequency: int                         # 0 = zero coupon
    day_count: DayCount
    calendar: BusinessCalendar = field(default_factory=BusinessCalendar)
    bdc: BDC = BDC.FOLLOWING
    stub: Stub = Stub.SHORT_FIRST
    eom: bool = False
    first_coupon_date: date | None = None
    redemption_pct: Fraction = HUNDRED
    settlement_days: int = 1
    ex_coupon_days: int = 0
    amortization: tuple[tuple[date, Fraction], ...] = ()   # (coupon date, % of original face)
    yield_compounding: int | None = None   # zero-coupon yield compounding (default 1 = annual)
    call_schedule: tuple[tuple[date, Fraction], ...] = ()  # issuer calls: (coupon date, price per 100)

    # ------------------------------------------------------------------ build
    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Bond":
        try:
            bond_id = str(raw["bond_id"]).strip()
            if not bond_id:
                raise TermSheetError("bond_id must be non-empty")
            issue = parse_date(raw["issue_date"])
            maturity = parse_date(raw["maturity_date"])
            frequency = int(raw.get("frequency", 2))
            coupon = to_fraction(raw.get("coupon_rate", 0), "coupon_rate")
            dc = DayCount.parse(raw.get("day_count", "30/360"))
            holidays = frozenset(parse_date(h) for h in raw.get("holidays", ()))
            calendar = get_calendar(raw.get("calendar", "WEEKENDS"), holidays)
            bdc = BDC.parse(raw.get("business_day_convention", "FOLLOWING"))
            stub = Stub.parse(raw.get("stub", "SHORT_FIRST"))
            eom = bool(raw.get("eom", False))
            fc = raw.get("first_coupon_date")
            first_coupon = parse_date(fc) if fc else None
            redemption = to_fraction(raw.get("redemption_pct", 100), "redemption_pct")
            settlement_days = int(raw.get("settlement_days", 1))
            ex_coupon_days = int(raw.get("ex_coupon_days", 0))
            amort = tuple(
                (parse_date(a["date"]), to_fraction(a["percent"], "amortization.percent"))
                for a in raw.get("amortization", ())
            )
            calls = tuple(sorted(
                (parse_date(c["date"]), to_fraction(c["price"], "call_schedule.price"))
                for c in raw.get("call_schedule", ())
            ))
            comp = raw.get("yield_compounding")
            comp = int(comp) if comp is not None else None
        except TermSheetError:
            raise
        except KeyError as exc:
            raise TermSheetError(f"missing required field {exc.args[0]!r}") from exc
        except (TypeError, ValueError) as exc:
            raise TermSheetError(str(exc)) from exc
        bond = cls(
            bond_id=bond_id, issue_date=issue, maturity_date=maturity, coupon_rate=coupon,
            frequency=frequency, day_count=dc, calendar=calendar, bdc=bdc, stub=stub, eom=eom,
            first_coupon_date=first_coupon, redemption_pct=redemption,
            settlement_days=settlement_days, ex_coupon_days=ex_coupon_days,
            amortization=amort, yield_compounding=comp, call_schedule=calls,
        )
        bond.validate()
        return bond

    def validate(self) -> None:
        if self.maturity_date <= self.issue_date:
            raise TermSheetError(f"{self.bond_id}: maturity must be after issue date")
        if self.coupon_rate < 0 or self.coupon_rate > 1:
            raise TermSheetError(f"{self.bond_id}: coupon_rate must be in [0, 1] (decimal, 0.0725 = 7.25%)")
        if self.frequency == 0:
            if self.coupon_rate != 0:
                raise TermSheetError(f"{self.bond_id}: zero-coupon bond (frequency 0) must have coupon_rate 0")
            if self.amortization:
                raise TermSheetError(f"{self.bond_id}: zero-coupon bonds cannot amortize")
            if self.day_count is DayCount.ACT_ACT_ICMA:
                raise TermSheetError(f"{self.bond_id}: ACT/ACT ICMA needs a coupon frequency")
        if self.redemption_pct <= 0:
            raise TermSheetError(f"{self.bond_id}: redemption_pct must be positive")
        if not (0 <= self.settlement_days <= 10):
            raise TermSheetError(f"{self.bond_id}: settlement_days must be in [0, 10]")
        if not (0 <= self.ex_coupon_days <= 31):
            raise TermSheetError(f"{self.bond_id}: ex_coupon_days must be in [0, 31]")
        if self.yield_compounding is not None and self.yield_compounding not in (1, 2, 4, 12):
            raise TermSheetError(f"{self.bond_id}: yield_compounding must be 1, 2, 4 or 12")
        if self.amortization:
            total = sum((p for _, p in self.amortization), ZERO)
            if any(p <= 0 for _, p in self.amortization):
                raise TermSheetError(f"{self.bond_id}: amortization percents must be positive")
            if total >= 100:
                raise TermSheetError(f"{self.bond_id}: amortization must total < 100% (balance redeems at maturity)")
            dates = [d for d, _ in self.amortization]
            if len(set(dates)) != len(dates):
                raise TermSheetError(f"{self.bond_id}: duplicate amortization dates")
        if self.call_schedule:
            if self.is_zero_coupon:
                raise TermSheetError(f"{self.bond_id}: call schedules need a coupon schedule")
            cds = [d for d, _ in self.call_schedule]
            if len(set(cds)) != len(cds):
                raise TermSheetError(f"{self.bond_id}: duplicate call dates")
            ends = {p.accrual_end for p in self.schedule}
            for d, px in self.call_schedule:
                if px <= 0:
                    raise TermSheetError(f"{self.bond_id}: call price must be positive")
                if d not in ends or not (self.issue_date < d < self.maturity_date):
                    raise TermSheetError(f"{self.bond_id}: call date {d} is not an intermediate coupon date")
        # Force schedule + cash-flow construction so every error surfaces at load time.
        try:
            _ = self.cashflows
        except ValueError as exc:
            if isinstance(exc, TermSheetError):
                raise
            raise TermSheetError(f"{self.bond_id}: {exc}") from exc

    # --------------------------------------------------------------- schedule
    @property
    def is_zero_coupon(self) -> bool:
        return self.frequency == 0

    @property
    def compounding(self) -> int:
        """Compounding frequency used for the yield-to-maturity."""
        if self.is_zero_coupon:
            return self.yield_compounding or 1
        return self.frequency

    @cached_property
    def schedule(self) -> tuple[Period, ...]:
        if self.is_zero_coupon:
            return (
                Period(0, self.issue_date, self.maturity_date,
                       self.calendar.adjust(self.maturity_date, self.bdc), False, True),
            )
        return generate_schedule(
            self.issue_date, self.maturity_date, self.frequency,
            calendar=self.calendar, bdc=self.bdc, stub=self.stub, eom=self.eom,
            first_coupon=self.first_coupon_date,
        )

    @cached_property
    def _grid(self) -> tuple[date, date, bool]:
        """Regular-grid anchor for ICMA notional periods: (backward anchor, forward anchor, eom).
        The EOM rule only applies when the anchor itself is a month end."""
        back = self.schedule[0].backward if self.schedule else True
        anchor = self.maturity_date if back else self.issue_date
        return self.maturity_date, self.issue_date, self.eom and is_eom(anchor)

    def _icma_anchor(self, period: Period) -> date:
        return self._grid[0] if period.backward else self._grid[1]

    @cached_property
    def _period_ends(self) -> list[date]:
        return [p.accrual_end for p in self.schedule]

    def accrual_fraction(self, period: Period, d1: date, d2: date) -> Fraction:
        """Exact coupon year fraction for ``[d1, d2]`` within ``period``."""
        return year_fraction(
            self.day_count, d1, d2,
            period_start=period.accrual_start, period_end=period.accrual_end,
            frequency=self.frequency or None, backward=period.backward, eom=self._grid[2],
            maturity=self.maturity_date, anchor=self._icma_anchor(period),
        )

    def period_count(self, period: Period, d1: date, d2: date) -> Fraction:
        """Time between ``d1`` and ``d2`` measured in *coupon periods* (street convention).

        30/360-family bonds count 30/360 time; actual-day bonds count actual days
        against the (notional) regular period length (ICMA rule). A regular period
        is therefore exactly 1, a stub is its fraction of a regular period.
        """
        f = self.compounding
        if self.is_zero_coupon:
            dc = DayCount.ACT_365F if self.day_count is DayCount.ACT_ACT_ICMA else self.day_count
            return f * year_fraction(dc, d1, d2, maturity=self.maturity_date)
        if self.day_count.is_thirty:
            return f * year_fraction(self.day_count, d1, d2, maturity=self.maturity_date)
        return f * icma_fraction(
            d1, d2, period_start=period.accrual_start, period_end=period.accrual_end,
            frequency=self.frequency, backward=period.backward, eom=self._grid[2],
            anchor=self._icma_anchor(period),
        )

    @cached_property
    def period_lengths(self) -> tuple[Fraction, ...]:
        """Length of every full coupon period in coupon periods (1 for regular periods).
        Cached once per bond so pricing a new settlement date only needs one day count."""
        return tuple(self.period_count(p, p.accrual_start, p.accrual_end) for p in self.schedule)

    @cached_property
    def cashflows(self) -> tuple[CashFlow, ...]:
        sched = self.schedule
        ends = {p.accrual_end: p for p in sched}
        amort: dict[date, Fraction] = {}
        for d, pct in self.amortization:
            if d not in ends or d == self.maturity_date:
                raise TermSheetError(
                    f"{self.bond_id}: amortization date {d} is not an intermediate coupon date"
                )
            amort[d] = pct
        outstanding = Fraction(1)
        flows: list[CashFlow] = []
        for p in sched:
            coupon = ZERO
            if not self.is_zero_coupon:
                coupon = HUNDRED * outstanding * self.coupon_rate * self.accrual_fraction(
                    p, p.accrual_start, p.accrual_end
                )
            if p.accrual_end == self.maturity_date:
                principal = outstanding * self.redemption_pct
                out_during = outstanding
                outstanding = ZERO
            else:
                principal = amort.get(p.accrual_end, ZERO)
                out_during = outstanding
                outstanding -= principal / HUNDRED
            flows.append(CashFlow(p, coupon, principal, out_during))
        return tuple(flows)

    # ----------------------------------------------------------- settlement
    def settlement_date(self, trade_date: date) -> date:
        return self.calendar.add_business_days(trade_date, self.settlement_days)

    def current_index(self, settle: date) -> int:
        """Index of the period whose ``[accrual_start, accrual_end)`` contains ``settle``.

        Coupon entitlement is decided on the *unadjusted* coupon date: a buyer
        settling on or after an (unadjusted) coupon date is not entitled to it.
        """
        if settle < self.issue_date:
            raise TermSheetError(f"{self.bond_id}: settlement {settle} before issue date {self.issue_date}")
        if settle >= self.maturity_date:
            raise TermSheetError(f"{self.bond_id}: settlement {settle} on/after maturity {self.maturity_date}")
        return bisect_right(self._period_ends, settle)

    def is_ex_coupon(self, settle: date) -> bool:
        if self.ex_coupon_days == 0 or self.is_zero_coupon:
            return False
        p = self.schedule[self.current_index(settle)]
        return 0 < (p.accrual_end - settle).days <= self.ex_coupon_days and p.accrual_end != self.maturity_date

    def accrued_interest(self, settle: date) -> Fraction:
        """Exact accrued interest per 100 original face (negative when ex-coupon)."""
        if self.is_zero_coupon:
            return ZERO
        i = self.current_index(settle)
        cf = self.cashflows[i]
        p = cf.period
        acc = HUNDRED * cf.outstanding * self.coupon_rate * self.accrual_fraction(p, p.accrual_start, settle)
        if self.is_ex_coupon(settle):
            acc -= cf.coupon
        return acc
