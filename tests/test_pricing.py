"""Deterministic pricing tests: closed forms, textbook values, edge conditions."""

import math
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from bondpricer.bond import Bond, TermSheetError
from bondpricer.pricing import (
    PricingError, YieldNotFound, analytics, build_context, dirty_price, price_derivatives, yield_from_dirty,
)
from bondpricer.reference import dirty_price_exact

D = date


def bond(**kw):
    raw = {"bond_id": "T", "issue_date": "2024-01-15", "maturity_date": "2034-01-15",
           "coupon_rate": "0.07", "frequency": 2, "day_count": "30/360"}
    raw.update(kw)
    return Bond.from_dict(raw)


def test_par_bond_prices_at_par_on_coupon_dates():
    b = bond()
    for s in (D(2024, 1, 15), D(2027, 7, 15), D(2033, 7, 15)):
        a = analytics(b, s, ytm=0.07)
        assert a.accrued == 0
        assert a.clean_price == pytest.approx(100, abs=1e-10)


def test_textbook_modified_duration_10y_7pct_semiannual():
    a = analytics(bond(), D(2024, 1, 15), ytm=0.07)
    # closed form for a par bond: D_mod = (1/y) * (1 - (1+y/2)^-20)
    assert a.modified_duration == pytest.approx((1 / 0.07) * (1 - 1.035 ** -20), rel=1e-12)
    assert a.macaulay_duration == pytest.approx(a.modified_duration * 1.035, rel=1e-12)


def test_zero_coupon_closed_form():
    z = Bond.from_dict({"bond_id": "Z", "issue_date": "2024-06-15", "maturity_date": "2029-06-15",
                        "coupon_rate": 0, "frequency": 0, "day_count": "ACT/365F"})
    s = D(2025, 6, 15)
    t = (D(2029, 6, 15) - s).days / 365
    a = analytics(z, s, ytm=0.08)
    assert a.dirty_price == pytest.approx(100 / 1.08 ** t, rel=1e-14)
    assert a.macaulay_duration == pytest.approx(t, rel=1e-14)
    assert a.accrued == 0


def test_accrued_interest_is_exact_rational():
    b = bond(coupon_rate="0.0725", day_count="ACT/ACT ICMA", issue_date="2024-02-29",
             maturity_date="2031-08-31", eom=True)
    acc = b.accrued_interest(D(2025, 1, 10))
    assert acc == Fraction(725, 100) * Fraction(132, 2 * 181)  # 132 days of a 181-day period


def test_ex_coupon_gives_negative_accrued_and_drops_coupon():
    b = bond(day_count="30/360", issue_date="2023-05-15", maturity_date="2033-05-15",
             coupon_rate="0.071", ex_coupon_days=7)
    s = D(2026, 11, 11)
    assert b.is_ex_coupon(s)
    assert b.accrued_interest(s) == -Fraction(71, 10) * Fraction(4, 360)
    cum = build_context(b, D(2026, 11, 5))     # before the ex window -> full coupon present
    ex = build_context(b, s)
    assert len(ex.flows) == len(cum.flows) - 1


def test_amortizing_bond_principal_sums_to_100():
    b = Bond.from_dict({"bond_id": "A", "issue_date": "2024-04-01", "maturity_date": "2029-04-01",
                        "coupon_rate": 0.095, "frequency": 4, "day_count": "ACT/365F",
                        "amortization": [{"date": "2026-04-01", "percent": 25},
                                         {"date": "2027-04-01", "percent": 25}]})
    assert sum(cf.principal for cf in b.cashflows) == 100
    after = [cf for cf in b.cashflows if cf.period.accrual_start >= D(2027, 4, 1)]
    assert all(cf.outstanding == Fraction(1, 2) for cf in after)


def test_redemption_premium_paid_at_maturity():
    b = bond(redemption_pct="101.5")
    assert b.cashflows[-1].principal == Fraction(203, 2)


def test_negative_yields_supported():
    b = bond()
    a = analytics(b, D(2026, 12, 7), ytm=-0.005)
    back = analytics(b, D(2026, 12, 7), clean_price=a.clean_price)
    assert back.ytm == pytest.approx(-0.005, abs=1e-12)


def test_long_dated_monthly_bond_does_not_overflow():
    # Regression: exp() overflow when the bracket probes y -> -0.99*f with ~360 periods.
    b = bond(frequency=12, maturity_date="2054-01-15", day_count="ACT/ACT ISDA", coupon_rate="0.0958")
    a = analytics(b, D(2025, 3, 3), clean_price=163.79)
    assert math.isfinite(a.ytm) and a.ytm < 0.0958


@pytest.mark.parametrize("price", [0.0, -5.0, float("nan"), float("inf"), 1e-6])
def test_unreachable_or_invalid_prices_raise(price):
    ctx = build_context(bond(), D(2026, 1, 15))
    with pytest.raises(YieldNotFound):
        yield_from_dirty(ctx, price)


def test_settlement_outside_life_raises():
    b = bond()
    with pytest.raises(TermSheetError):
        build_context(b, D(2023, 12, 31))
    with pytest.raises(TermSheetError):
        build_context(b, D(2034, 1, 15))


def test_one_day_before_maturity():
    b = bond()
    a = analytics(b, D(2034, 1, 14), ytm=0.07)
    assert a.remaining_flows == 1
    assert a.dirty_price == pytest.approx(103.5 / 1.035 ** (1 / 180), rel=1e-14)


def test_yield_must_keep_compounding_base_positive():
    ctx = build_context(bond(), D(2026, 1, 15))
    with pytest.raises(PricingError):
        dirty_price(ctx, -2.0)


def test_analytics_argument_validation():
    with pytest.raises(PricingError):
        analytics(bond(), D(2026, 1, 15))
    with pytest.raises(PricingError):
        analytics(bond(), D(2026, 1, 15), ytm=0.07, clean_price=100)


def test_derivatives_match_finite_differences():
    ctx = build_context(bond(), D(2026, 3, 3))
    y, h = 0.0731, 1e-5
    p, d1, d2 = price_derivatives(ctx, y)
    fd1 = (dirty_price(ctx, y + h) - dirty_price(ctx, y - h)) / (2 * h)
    fd2 = (dirty_price(ctx, y + h) - 2 * p + dirty_price(ctx, y - h)) / h ** 2
    assert d1 == pytest.approx(fd1, rel=1e-7)
    assert d2 == pytest.approx(fd2, rel=1e-4)


def test_float_path_matches_50_digit_reference():
    ctx = build_context(bond(frequency=12, maturity_date="2054-01-15"), D(2025, 3, 3))
    fast = dirty_price(ctx, 0.0815)
    ref = dirty_price_exact(ctx, Decimal("0.0815"))
    assert abs(Decimal(fast) - ref) < Decimal("1e-10")
