"""Property-based invariant tests (Hypothesis) over randomly generated term sheets.

Each invariant is checked on hundreds of random bonds covering every day-count,
frequency, stub type, business-day convention, EOM flag, ex-coupon window,
amortization and redemption premium the generator can produce.
"""

import os
import random
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from bondpricer.bond import Bond, TermSheetError
from bondpricer.curve import ZeroCurve, price_from_curve, z_spread
from bondpricer.daycount import DayCount
from bondpricer.generator import default_curve, random_term_sheet
from bondpricer.pricing import PricingError, analytics, build_context, dirty_price, price_derivatives, yield_from_dirty
from bondpricer.reference import dirty_price_exact

# INVARIANT_EXAMPLES=5000 make test   -> thorough run; default keeps the suite fast
# Default run is derandomized so the Docker build gate is reproducible; the thorough
# run explores fresh random examples every time.
N = int(os.environ.get("INVARIANT_EXAMPLES", "300"))
DERANDOMIZE = "INVARIANT_EXAMPLES" not in os.environ
SETTINGS = settings(max_examples=N, deadline=None, derandomize=DERANDOMIZE,
                    suppress_health_check=[HealthCheck.too_slow])
HALF = settings(max_examples=max(1, N // 2), deadline=None, derandomize=DERANDOMIZE)
THIRD = settings(max_examples=max(1, N // 3), deadline=None, derandomize=DERANDOMIZE)


def make_case(seed: int, frac: float):
    rng = random.Random(seed)
    try:
        b = Bond.from_dict(random_term_sheet(rng, seed))
    except TermSheetError:
        return None
    life = (b.maturity_date - b.issue_date).days
    if life < 3:
        return None
    settle = b.issue_date + timedelta(days=min(life - 1, int(frac * life)))
    return b, settle


seeds = st.integers(min_value=0, max_value=10**9)
fracs = st.floats(min_value=0.0, max_value=0.999)
yields = st.floats(min_value=-0.02, max_value=0.40)


@SETTINGS
@given(seeds, fracs, yields)
def test_price_yield_round_trip(seed, frac, y):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    ctx = build_context(b, s)
    p = dirty_price(ctx, y)
    assume(1e-6 < p < 1e6)
    y2 = yield_from_dirty(ctx, p)
    assert abs(y2 - y) < 1e-9
    assert abs(dirty_price(ctx, y2) - p) <= 1e-10 * max(1.0, p)


@SETTINGS
@given(seeds, fracs, yields, st.floats(min_value=1e-4, max_value=0.05))
def test_price_strictly_decreasing_and_convex_in_yield(seed, frac, y, dy):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    ctx = build_context(b, s)
    p0, d1, d2 = price_derivatives(ctx, y)
    assert dirty_price(ctx, y + dy) < p0
    assert d1 < 0 and d2 > 0
    a = analytics(b, s, ytm=y, ctx=ctx)
    assert a.modified_duration > 0 and a.convexity > 0 and a.dv01 > 0


@SETTINGS
@given(seeds, fracs, yields)
def test_dirty_equals_clean_plus_accrued(seed, frac, y):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    a = analytics(b, s, ytm=y)
    assert a.dirty_price - a.clean_price == pytest.approx(a.accrued, abs=1e-9)


@SETTINGS
@given(seeds)
def test_schedule_and_cashflow_invariants(seed):
    case = make_case(seed, 0.5)
    assume(case)
    b, _ = case
    sched = b.schedule
    assert sched[0].accrual_start == b.issue_date and sched[-1].accrual_end == b.maturity_date
    for p, q in zip(sched, sched[1:]):
        assert p.accrual_end == q.accrual_start                 # contiguous, no gaps/overlaps
        assert p.payment_date <= q.payment_date
    for p in sched:
        assert b.calendar.is_business_day(p.payment_date) or p.payment_date == p.accrual_end
    # principal conservation: amortization + final balance x redemption
    amort = sum((pct for _, pct in b.amortization), Fraction(0))
    expected = amort + (1 - amort / 100) * b.redemption_pct
    assert sum(cf.principal for cf in b.cashflows) == expected
    # regular periods measure exactly one coupon period
    if not b.is_zero_coupon and not b.day_count.is_thirty:
        for p, n in zip(sched, b.period_lengths):
            if not p.is_stub:
                assert n == 1
    # ACT/ACT ICMA regular coupon == coupon_rate / frequency exactly
    if b.day_count is DayCount.ACT_ACT_ICMA:
        for cf in b.cashflows:
            if not cf.period.is_stub:
                assert cf.coupon == 100 * cf.outstanding * b.coupon_rate / b.frequency


@SETTINGS
@given(seeds, fracs)
def test_accrued_bounds(seed, frac):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    acc = b.accrued_interest(s)
    cf = b.cashflows[b.current_index(s)]
    if b.is_ex_coupon(s):
        assert -cf.coupon <= acc <= 0
    else:
        assert 0 <= acc <= cf.coupon
        if s == cf.period.accrual_start:
            assert acc == 0


@HALF
@given(seeds, fracs, st.floats(min_value=-0.01, max_value=0.25))
def test_float_engine_parity_with_50_digit_reference(seed, frac, y):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    ctx = build_context(b, s)
    fast = Decimal(dirty_price(ctx, y))
    ref = dirty_price_exact(ctx, Decimal(y))
    assert abs(fast - ref) <= Decimal("1e-12") * max(Decimal(1), ref)


@HALF
@given(seeds, fracs, st.floats(min_value=-0.02, max_value=0.05))
def test_z_spread_round_trip(seed, frac, z):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    curve = ZeroCurve.from_dict(default_curve())
    p = price_from_curve(b, s, curve, z)
    if all(fl.pay_date <= s for fl in build_context(b, s).flows):
        with pytest.raises(PricingError):           # spread is undefined, must not return junk
            z_spread(b, s, curve, p)
        return
    assert abs(z_spread(b, s, curve, p) - z) < 1e-9


@THIRD
@given(seeds, fracs)
def test_determinism_same_input_same_bits(seed, frac):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    b2 = Bond.from_dict(random_term_sheet(random.Random(seed), seed))   # fresh object, no caches
    a1 = analytics(b, s, ytm=0.0777)
    a2 = analytics(b2, s, ytm=0.0777)
    assert a1 == a2


@THIRD
@given(seeds, st.floats(min_value=0.0, max_value=0.15))
def test_pull_to_par_across_coupon_date(seed, y):
    """At a constant yield, dirty price just after a coupon date = value before - coupon paid
    (up to one day of carry): no value is created or destroyed by a coupon payment."""
    case = make_case(seed, 0.5)
    assume(case)
    b, _ = case
    assume(not b.is_zero_coupon and len(b.schedule) >= 3 and b.ex_coupon_days == 0)
    p = b.schedule[1]
    cpn_date = p.accrual_end
    before = cpn_date - timedelta(days=1)
    assume(before > p.accrual_start)
    d_before = analytics(b, before, ytm=y).dirty_price
    d_after = analytics(b, cpn_date, ytm=y).dirty_price
    paid = float(b.cashflows[1].total)
    carry = d_before * 0.01  # one day of carry is far below 1% of price
    assert abs((d_before - paid) - d_after) < carry
