"""Golden-value tests for day-count conventions (ISDA 1998 Act/Act memo, ISDA 2006 4.16)."""

from datetime import date
from fractions import Fraction

import pytest

from bondpricer.daycount import DayCount, DayCountError, year_fraction

D = date


def yf(dc, d1, d2, **kw):
    return year_fraction(DayCount.parse(dc), d1, d2, **kw)


# ---- ISDA 1998 "Actual/Actual" memo examples -------------------------------------------
def test_act_act_isda_split_by_calendar_year():
    # 1 Nov 2003 -> 1 May 2004: 61/365 + 121/366
    assert yf("ACT/ACT ISDA", D(2003, 11, 1), D(2004, 5, 1)) == Fraction(61, 365) + Fraction(121, 366)


def test_icma_regular_period_is_exactly_one_over_frequency():
    v = yf("ACT/ACT ICMA", D(2003, 11, 1), D(2004, 5, 1),
           period_start=D(2003, 11, 1), period_end=D(2004, 5, 1), frequency=2)
    assert v == Fraction(1, 2)


def test_icma_short_first_period():
    # 1 Feb 1999 -> 1 Jul 1999, annual, regular date 1 Jul: 150 / 365
    v = yf("ACT/ACT ICMA", D(1999, 2, 1), D(1999, 7, 1),
           period_start=D(1999, 2, 1), period_end=D(1999, 7, 1), frequency=1)
    assert v == Fraction(150, 365)


def test_icma_long_first_period():
    # 15 Aug 2002 -> 15 Jul 2004, annual: 334/365 + 366/366
    v = yf("ACT/ACT ICMA", D(2002, 8, 15), D(2004, 7, 15),
           period_start=D(2002, 8, 15), period_end=D(2004, 7, 15), frequency=1)
    assert v == Fraction(334, 365) + 1
    assert round(float(v), 5) == 1.91507


def test_icma_short_last_period_forward():
    # 30 Jul 1999 -> 30 Jan 2000 regular semi-annual measured forward: 184/(2*184)
    v = yf("ACT/ACT ICMA", D(1999, 7, 30), D(2000, 1, 30),
           period_start=D(1999, 7, 30), period_end=D(2000, 1, 30), frequency=2, backward=False)
    assert v == Fraction(1, 2)
    # same dates under ACT/ACT ISDA: 155/365 + 29/366
    assert yf("ACT/ACT ISDA", D(1999, 7, 30), D(2000, 1, 30)) == Fraction(155, 365) + Fraction(29, 366)


def test_icma_partial_accrual_inside_regular_period():
    v = yf("ACT/ACT ICMA", D(2024, 2, 29), D(2024, 6, 1),
           period_start=D(2024, 2, 29), period_end=D(2024, 8, 31), frequency=2, eom=True)
    assert v == Fraction(93, 2 * 184)


# ---- 30/360 family ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "d1,d2,bond,e,eisda",
    [
        (D(2007, 2, 28), D(2007, 3, 31), 33, 32, 30),
        (D(2007, 1, 31), D(2007, 2, 28), 28, 28, 30),
        (D(2007, 1, 30), D(2007, 3, 31), 60, 60, 60),
        (D(2007, 1, 31), D(2007, 3, 31), 60, 60, 60),
        (D(2008, 2, 29), D(2008, 8, 31), 182, 181, 180),
        (D(2007, 7, 15), D(2008, 1, 15), 180, 180, 180),
    ],
)
def test_thirty_360_variants(d1, d2, bond, e, eisda):
    assert yf("30/360", d1, d2) == Fraction(bond, 360)
    assert yf("30E/360", d1, d2) == Fraction(e, 360)
    assert yf("30E/360 ISDA", d1, d2) == Fraction(eisda, 360)


def test_30e_360_isda_february_maturity_exception():
    # D2 = 29-Feb is the maturity date -> not moved to 30
    assert yf("30E/360 ISDA", D(2007, 8, 31), D(2008, 2, 29), maturity=D(2008, 2, 29)) == Fraction(179, 360)
    assert yf("30E/360 ISDA", D(2007, 8, 31), D(2008, 2, 29)) == Fraction(180, 360)


def test_act_fixed_bases():
    assert yf("ACT/360", D(2024, 1, 1), D(2025, 1, 1)) == Fraction(366, 360)
    assert yf("ACT/365F", D(2024, 1, 1), D(2025, 1, 1)) == Fraction(366, 365)


def test_aliases_and_errors():
    assert DayCount.parse("act/act") is DayCount.ACT_ACT_ICMA
    assert DayCount.parse(" 30e/360 ") is DayCount.THIRTY_E_360
    with pytest.raises(ValueError):
        DayCount.parse("BUS/252")
    with pytest.raises(DayCountError):
        yf("ACT/360", D(2025, 1, 2), D(2025, 1, 1))
    with pytest.raises(DayCountError):
        yf("ACT/ACT ICMA", D(2025, 1, 1), D(2025, 2, 1))   # needs period context


def test_zero_length_is_zero_for_every_convention():
    d = D(2025, 5, 31)
    for dc in DayCount:
        kw = dict(period_start=d, period_end=D(2025, 11, 30), frequency=2) if dc is DayCount.ACT_ACT_ICMA else {}
        assert year_fraction(dc, d, d, **kw) == 0
