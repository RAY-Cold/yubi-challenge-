from datetime import date, timedelta

import pytest

from bondpricer.bond import Bond, TermSheetError
from bondpricer.calendars import BDC, BusinessCalendar, get_calendar
from bondpricer.dates import add_months
from bondpricer.schedule import ScheduleError, Stub, generate_schedule

D = date
WK = BusinessCalendar()


def test_add_months_clamps_and_eom():
    assert add_months(D(2024, 1, 31), 1) == D(2024, 2, 29)
    assert add_months(D(2023, 1, 31), 1) == D(2023, 2, 28)
    assert add_months(D(2024, 2, 29), 6, eom=True) == D(2024, 8, 31)
    assert add_months(D(2024, 2, 29), 6, eom=False) == D(2024, 8, 29)
    assert add_months(D(2024, 3, 31), -1) == D(2024, 2, 29)


def test_business_day_conventions():
    sat = D(2026, 1, 31)  # Saturday, month end
    assert WK.adjust(sat, BDC.FOLLOWING) == D(2026, 2, 2)
    assert WK.adjust(sat, BDC.MODIFIED_FOLLOWING) == D(2026, 1, 30)
    assert WK.adjust(sat, BDC.PRECEDING) == D(2026, 1, 30)
    assert WK.adjust(sat, BDC.UNADJUSTED) == sat
    sun = D(2026, 3, 1)
    assert WK.adjust(sun, BDC.MODIFIED_PRECEDING) == D(2026, 3, 2)


def test_indian_fixed_holidays_and_settlement():
    cal = get_calendar("IN")
    assert not cal.is_business_day(D(2027, 1, 26))      # Republic Day (Tuesday)
    assert cal.add_business_days(D(2027, 1, 25), 1) == D(2027, 1, 27)
    assert cal.add_business_days(D(2026, 12, 4), 1) == D(2026, 12, 7)   # Fri -> Mon
    custom = get_calendar("IN", frozenset({D(2026, 12, 7)}))
    assert custom.add_business_days(D(2026, 12, 4), 1) == D(2026, 12, 8)


def test_calendar_without_business_days_fails_loudly():
    dead = BusinessCalendar("DEAD", frozenset(), frozenset(range(7)))
    with pytest.raises(ValueError):
        dead.adjust(D(2026, 1, 1), BDC.FOLLOWING)


def test_regular_backward_schedule():
    s = generate_schedule(D(2024, 1, 15), D(2029, 1, 15), 2, calendar=WK)
    assert len(s) == 10 and not any(p.is_stub for p in s)
    assert s[0].accrual_start == D(2024, 1, 15) and s[-1].accrual_end == D(2029, 1, 15)
    assert all(p.payment_date >= p.accrual_end for p in s)        # FOLLOWING


def test_short_and_long_first_stub():
    short = generate_schedule(D(2025, 3, 10), D(2030, 12, 15), 4, calendar=WK, stub=Stub.SHORT_FIRST)
    long_ = generate_schedule(D(2025, 3, 10), D(2030, 12, 15), 4, calendar=WK, stub=Stub.LONG_FIRST)
    assert short[0].is_stub and short[0].accrual_end == D(2025, 3, 15)
    assert long_[0].is_stub and long_[0].accrual_end == D(2025, 6, 15)
    assert len(long_) == len(short) - 1


def test_short_and_long_last_stub():
    s = generate_schedule(D(2025, 1, 31), D(2028, 3, 15), 2, calendar=WK, stub=Stub.SHORT_LAST)
    assert s[-1].is_stub and s[-1].accrual_start == D(2028, 1, 31)
    lg = generate_schedule(D(2025, 1, 31), D(2028, 3, 15), 2, calendar=WK, stub=Stub.LONG_LAST)
    assert lg[-1].is_stub and lg[-1].accrual_start == D(2027, 7, 31)


def test_eom_schedule_from_leap_day_never_drifts():
    s = generate_schedule(D(2024, 2, 29), D(2034, 8, 31), 2, calendar=WK, eom=True,
                          bdc=BDC.UNADJUSTED)
    for p in s:
        nxt = p.accrual_end + timedelta(days=1)
        assert nxt.day == 1, f"{p.accrual_end} is not a month end"


def test_first_coupon_date_must_be_on_grid():
    with pytest.raises(ScheduleError):
        generate_schedule(D(2025, 1, 1), D(2030, 6, 30), 2, calendar=WK, first_coupon=D(2025, 4, 17))
    s = generate_schedule(D(2025, 1, 1), D(2030, 6, 30), 2, calendar=WK, first_coupon=D(2025, 6, 30))
    assert s[0].accrual_end == D(2025, 6, 30)


def test_sub_period_bond_is_single_stub():
    s = generate_schedule(D(2026, 1, 10), D(2026, 3, 1), 2, calendar=WK)
    assert len(s) == 1 and s[0].is_stub


@pytest.mark.parametrize("bad", [
    {"maturity_date": "2020-01-01"},
    {"frequency": 3},
    {"coupon_rate": -0.01},
    {"coupon_rate": "abc"},
    {"day_count": "BUS/252"},
    {"frequency": 0},                                   # zero-coupon with coupon 7%
    {"amortization": [{"date": "2026-01-15", "percent": 120}]},
    {"amortization": [{"date": "2026-02-03", "percent": 10}]},   # not a coupon date
    {"settlement_days": 40},
])
def test_invalid_term_sheets_are_rejected(bad):
    raw = {"bond_id": "X", "issue_date": "2025-01-15", "maturity_date": "2030-01-15",
           "coupon_rate": 0.07, "frequency": 2, "day_count": "30/360"}
    raw.update(bad)
    with pytest.raises(TermSheetError):
        Bond.from_dict(raw)


def test_missing_field_is_term_sheet_error():
    with pytest.raises(TermSheetError):
        Bond.from_dict({"bond_id": "X", "issue_date": "2025-01-15"})
