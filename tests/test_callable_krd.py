"""Callable bonds (yield-to-call / yield-to-worst) and key-rate durations."""

import os
import random
import sys
from datetime import date
from pathlib import Path

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from bondpricer.bond import Bond, TermSheetError
from bondpricer.curve import ZeroCurve, flow_times, key_rate_durations, key_rate_durations_fd
from bondpricer.generator import default_curve
from bondpricer.pricing import analytics, build_context, yield_from_dirty, yield_to_worst

sys.path.insert(0, str(Path(__file__).parent))
from test_invariants import make_case  # noqa: E402

D = date
N = int(os.environ.get("INVARIANT_EXAMPLES", "200"))
DERAND = "INVARIANT_EXAMPLES" not in os.environ


def callable_bond(**kw):
    raw = {"bond_id": "C", "issue_date": "2024-07-01", "maturity_date": "2034-07-01",
           "coupon_rate": "0.0925", "frequency": 2, "day_count": "ACT/365F",
           "call_schedule": [{"date": "2027-07-01", "price": 101}, {"date": "2029-07-01", "price": 100}]}
    raw.update(kw)
    return Bond.from_dict(raw)


def test_yield_to_call_at_par_equals_coupon():
    b = callable_bond(day_count="30/360", coupon_rate="0.08",
                      call_schedule=[{"date": "2027-07-01", "price": 100}])
    s = D(2025, 7, 1)
    ctx = build_context(b, s, call=(D(2027, 7, 1), 100))
    assert len(ctx.flows) == 4                                  # 4 coupons, last one + redemption
    assert yield_from_dirty(ctx, 100.0) == pytest.approx(0.08, abs=1e-12)


def test_premium_bond_worst_is_a_call_discount_bond_worst_is_maturity():
    b = callable_bond()
    s = D(2026, 12, 7)
    prem = analytics(b, s, clean_price=104.5)
    ytw, when = yield_to_worst(b, s, prem.dirty_price, prem.ytm)
    assert ytw < prem.ytm and when == D(2027, 7, 1)
    disc = analytics(b, s, clean_price=96.0)
    ytw, when = yield_to_worst(b, s, disc.dirty_price, disc.ytm)
    assert ytw == disc.ytm and when == b.maturity_date


def test_past_calls_are_ignored():
    b = callable_bond()
    s = D(2028, 1, 3)                                           # after the 2027 call date
    a = analytics(b, s, clean_price=103.0)
    _, when = yield_to_worst(b, s, a.dirty_price, a.ytm)
    assert when in (D(2029, 7, 1), b.maturity_date)


@pytest.mark.parametrize("calls", [
    [{"date": "2027-08-15", "price": 101}],                     # not a coupon date
    [{"date": "2034-07-01", "price": 100}],                     # maturity is not a call
    [{"date": "2027-07-01", "price": 0}],
    [{"date": "2027-07-01", "price": 101}, {"date": "2027-07-01", "price": 100}],
])
def test_invalid_call_schedules(calls):
    with pytest.raises(TermSheetError):
        callable_bond(call_schedule=calls)


@settings(max_examples=N, deadline=None, derandomize=DERAND)
@given(st.integers(0, 10**9), st.floats(0.0, 0.999), st.floats(0.0, 0.2))
def test_non_callable_ytw_equals_ytm(seed, frac, y):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    assume(not b.call_schedule)
    a = analytics(b, s, ytm=y)
    assert yield_to_worst(b, s, a.dirty_price, a.ytm) == (a.ytm, b.maturity_date)


@settings(max_examples=N, deadline=None, derandomize=DERAND)
@given(st.integers(0, 10**9), st.floats(0.0, 0.999), st.floats(0.0, 0.2))
def test_ytw_never_exceeds_ytm(seed, frac, y):
    """Maturity is always a candidate redemption, so worst <= YTM; each call yield must
    reprice the same dirty price on its own truncated cash flows."""
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    a = analytics(b, s, ytm=y)
    ytw, when = yield_to_worst(b, s, a.dirty_price, a.ytm)
    assert ytw <= a.ytm
    if when != b.maturity_date:
        px = dict(b.call_schedule)[when]
        from bondpricer.pricing import dirty_price
        assert dirty_price(build_context(b, s, call=(when, px)), ytw) == pytest.approx(a.dirty_price, rel=1e-10)


@settings(max_examples=N, deadline=None, derandomize=DERAND)
@given(st.integers(0, 10**9), st.floats(0.0, 0.999), st.floats(-0.01, 0.03))
def test_key_rate_durations_sum_to_parallel_duration(seed, frac, z):
    case = make_case(seed, frac)
    assume(case)
    b, s = case
    curve = ZeroCurve.from_dict(default_curve())
    fl = flow_times(b, s)
    assume(any(t > 0 for t in fl[0]))
    krds, total = key_rate_durations(curve, fl, z)
    fd, eff = key_rate_durations_fd(curve, fl, z, bump=1e-6)  # small h: O(h^2) truncation ~1e-12
    assert all(k >= -1e-12 for k in krds)                       # positive flows: no negative bucket risk
    assert total == pytest.approx(eff, rel=1e-6, abs=1e-9)      # sum of buckets == parallel duration
    for a, b in zip(krds, fd):                                  # analytic == bump-and-reprice
        assert a == pytest.approx(b, rel=1e-6, abs=1e-9)


@pytest.mark.parametrize("interp", ["linear_zero", "log_linear_df"])
def test_krd_analytic_matches_fd_both_interpolations(interp):
    raw = dict(default_curve(), interpolation=interp)
    curve = ZeroCurve.from_dict(raw)
    b = callable_bond(call_schedule=[])
    fl = flow_times(b, D(2025, 3, 3))
    a, tot = key_rate_durations(curve, fl, 0.01)
    f, eff = key_rate_durations_fd(curve, fl, 0.01, bump=1e-6)
    assert tot == pytest.approx(eff, rel=1e-6)   # FD truncation error is O(h^2)
    assert a == pytest.approx(f, rel=1e-6, abs=1e-10)


def test_engine_reports_ytw_and_curve_risk(tmp_path):
    from bondpricer.engine import EngineConfig, run_pipeline
    out = tmp_path / "o"
    run_pipeline(Path(__file__).resolve().parents[1] / "data" / "sample", out, EngineConfig())
    rows = {ln.split(",")[0]: ln.split(",") for ln in (out / "results.csv").read_text().splitlines()}
    hdr = rows["quote_id"]
    e13 = dict(zip(hdr, rows["E13"]))
    assert float(e13["yield_to_worst"]) < float(e13["ytm"]) and e13["worst_date"] == "2027-07-01"
    risk = (out / "curve_risk.csv").read_text().splitlines()
    assert risk[0].startswith("quote_id,bond_id,krd_0.25y") and len(risk) > 100
