"""Yield <-> price conversion and risk analytics (street / ICMA convention).

    DirtyPrice(y) = sum_k CF_k * (1 + y/f) ** (-t_k)

``t_k`` is the time from settlement to the k-th remaining (unadjusted) coupon
date measured in coupon periods (see ``Bond.period_count``), ``f`` the yield
compounding frequency. Cash flows and times are exact rationals; only the
discounting loop runs in IEEE-754 float64 (parity with a 50-digit Decimal
reference is asserted in the test-suite).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from .bond import Bond, TermSheetError

PRICE_TOL = 1e-12
MAX_ITER = 100
Y_MAX = 10.0  # 1000% - anything above is treated as "no solution"


class PricingError(ValueError):
    pass


class YieldNotFound(PricingError):
    pass


@dataclass(frozen=True, slots=True)
class FlowPoint:
    pay_date: date
    t: Fraction            # coupon periods from settlement (exact)
    amount: Fraction       # per 100 original face (exact)


@dataclass(frozen=True, slots=True)
class PricingContext:
    """Everything that depends on (bond, settlement) but not on the yield.

    Built once and reused by the solver, so each Newton iteration is a tight
    float loop over ``n`` remaining cash flows.
    """

    bond_id: str
    settle: date
    f: int
    accrued: Fraction
    flows: tuple[FlowPoint, ...]
    t: tuple[float, ...]
    cf: tuple[float, ...]

    @property
    def accrued_f(self) -> float:
        return float(self.accrued)


def build_context(bond: Bond, settle: date, call: tuple[date, Fraction] | None = None) -> PricingContext:
    """Remaining flows after ``settle``. With ``call=(date, price)`` the bond is treated as
    redeemed on that coupon date at ``price`` per 100 of outstanding (yield-to-call)."""
    i = bond.current_index(settle)
    flows: list[FlowPoint] = []
    ex = bond.is_ex_coupon(settle)
    lengths = bond.period_lengths
    cum = Fraction(0)
    for j in range(i, len(bond.cashflows)):
        cf = bond.cashflows[j]
        p = cf.period
        is_call = call is not None and p.accrual_end == call[0]
        principal = cf.outstanding * call[1] if is_call else cf.principal
        coupon = Fraction(0) if (j == i and ex) else cf.coupon
        cum = bond.period_count(p, settle, p.accrual_end) if j == i else cum + lengths[j]
        amount = coupon + principal
        if amount != 0:
            flows.append(FlowPoint(p.payment_date, cum, amount))
        if is_call:
            break
    if not flows:
        raise PricingError(f"{bond.bond_id}: no remaining cash flows after {settle}")
    # t == 0 is legitimate: under 30E/360 the 30th -> 31st is zero days, so a flow one
    # calendar day away can be zero periods away. Negative time would be a logic error.
    if flows[0].t < 0:
        raise PricingError(f"{bond.bond_id}: negative time to first flow")  # pragma: no cover
    return PricingContext(
        bond.bond_id, settle, bond.compounding, bond.accrued_interest(settle), tuple(flows),
        tuple(float(fl.t) for fl in flows), tuple(float(fl.amount) for fl in flows),
    )


def _check_yield(ctx: PricingContext, y: float) -> float:
    if not math.isfinite(y):
        raise PricingError("yield must be finite")
    base = 1.0 + y / ctx.f
    if base <= 0.0:
        raise PricingError(f"yield {y} <= -{ctx.f} (compounding base must be positive)")
    return base


_EXP_MAX = 709.0  # math.exp overflows above ~709.78


def _disc(t: float, lb: float) -> float:
    """(1+y/f)^(-t) computed as exp(-t*ln base); saturates to +inf instead of raising
    OverflowError for deeply negative trial yields on long-dated monthly bonds."""
    e = -t * lb
    return math.inf if e > _EXP_MAX else math.exp(e)


def dirty_price(ctx: PricingContext, y: float) -> float:
    base = _check_yield(ctx, y)
    lb = math.log(base)
    total = 0.0
    for t, c in zip(ctx.t, ctx.cf):      # fixed order -> deterministic summation
        total += c * _disc(t, lb)
    return total


def price_derivatives(ctx: PricingContext, y: float) -> tuple[float, float, float]:
    """Return ``(P, dP/dy, d2P/dy2)`` in one pass."""
    base = _check_yield(ctx, y)
    lb = math.log(base)
    f = ctx.f
    p = d1 = d2 = 0.0
    for t, c in zip(ctx.t, ctx.cf):
        pv = c * _disc(t, lb)
        p += pv
        d1 -= t * pv
        d2 += t * (t + 1.0) * pv
    inv = 1.0 / (f * base)
    return p, d1 * inv, d2 * inv * inv


def yield_from_dirty(ctx: PricingContext, target: float, guess: float = 0.07) -> float:
    """Safeguarded Newton: Newton steps inside a shrinking bracket, bisection fallback.

    ``P(y)`` is strictly decreasing for positive cash flows, so a solution is
    unique if it exists. Fully deterministic (no randomness, bounded iterations).
    """
    if not math.isfinite(target) or target <= 0.0:
        raise YieldNotFound(f"{ctx.bond_id}: dirty price must be positive and finite, got {target}")
    # Any positive price has a root in (-f, Y_MAX] because P -> inf as 1 + y/f -> 0 (for t > 0).
    # A floor like -0.99f is NOT enough: a short-dated call priced far above its redemption
    # value needs a yield-to-call below it (found by the YTW property test).
    lo = -ctx.f * (1.0 - 1e-9)
    hi = Y_MAX
    if dirty_price(ctx, hi) > target:
        raise YieldNotFound(f"{ctx.bond_id}: dirty price {target:.6f} implies yield above {Y_MAX:.0%}")
    if dirty_price(ctx, lo) < target:
        raise YieldNotFound(f"{ctx.bond_id}: dirty price {target:.6f} implies yield below {lo:.4f}")
    y = min(max(guess, lo), hi)
    tol = PRICE_TOL * max(1.0, target)
    for _ in range(MAX_ITER):
        p, dp, _ = price_derivatives(ctx, y)
        diff = p - target
        if abs(diff) <= tol:
            return y
        if diff > 0:
            lo = y        # price too high -> yield must rise
        else:
            hi = y
        y_new = y - diff / dp if (dp != 0.0 and math.isfinite(diff)) else (lo + hi) / 2
        if not (lo < y_new < hi):  # also catches NaN
            y_new = 0.5 * (lo + hi)
        if hi - lo <= 1e-15:
            return y_new
        y = y_new
    raise YieldNotFound(f"{ctx.bond_id}: solver did not converge in {MAX_ITER} iterations")  # pragma: no cover


def yield_to_worst(bond: Bond, settle: date, dirty: float, ytm: float | None = None) -> tuple[float, date]:
    """Lowest yield over redemption at maturity and at every remaining call date.

    For a callable bond the investor must assume the issuer acts against them:
    it calls when that is cheapest for the issuer, i.e. when the investor's
    yield is lowest. Returns ``(yield, redemption date)``.
    """
    if ytm is None:
        ytm = yield_from_dirty(build_context(bond, settle), dirty)
    best = (ytm, bond.maturity_date)
    for d, px in bond.call_schedule:
        if d <= settle:
            continue
        cctx = build_context(bond, settle, call=(d, px))
        if dirty_price(cctx, best[0]) >= dirty:
            # P is decreasing in y: if the call flows are worth >= dirty at the current best
            # yield, matching dirty needs a *higher* yield, so this call cannot be the worst.
            # This also skips calls days away priced far below the call price (YTC > 1000%).
            continue
        y = yield_from_dirty(cctx, dirty, guess=ytm)
        if y < best[0]:
            best = (y, d)
    return best


@dataclass(frozen=True, slots=True)
class Analytics:
    bond_id: str
    settlement_date: date
    clean_price: float
    dirty_price: float
    accrued: float
    ytm: float
    macaulay_duration: float   # years
    modified_duration: float   # years
    convexity: float           # years^2
    dv01: float                # price change per 1bp, per 100 face (positive)
    ex_coupon: bool
    next_coupon_date: date
    remaining_flows: int


def analytics(bond: Bond, settle: date, *, ytm: float | None = None,
              clean_price: float | None = None, ctx: PricingContext | None = None) -> Analytics:
    if (ytm is None) == (clean_price is None):
        raise PricingError("provide exactly one of ytm or clean_price")
    ctx = ctx or build_context(bond, settle)
    acc = ctx.accrued_f
    if ytm is None:
        ytm = yield_from_dirty(ctx, float(clean_price) + acc, guess=float(bond.coupon_rate) or 0.07)
    p, dp, d2p = price_derivatives(ctx, ytm)
    f = ctx.f
    lb = math.log(1.0 + ytm / f)
    mac = sum(t * c * _disc(t, lb) for t, c in zip(ctx.t, ctx.cf)) / (f * p)
    i = bond.current_index(settle)
    return Analytics(
        bond_id=bond.bond_id,
        settlement_date=settle,
        clean_price=p - acc,
        dirty_price=p,
        accrued=acc,
        ytm=ytm,
        macaulay_duration=mac,
        modified_duration=-dp / p,
        convexity=d2p / p,
        dv01=-dp * 1e-4,
        ex_coupon=bond.is_ex_coupon(settle),
        next_coupon_date=bond.schedule[i].payment_date,
        remaining_flows=len(ctx.flows),
    )


__all__ = [
    "Analytics", "PricingContext", "PricingError", "TermSheetError", "YieldNotFound",
    "analytics", "build_context", "dirty_price", "price_derivatives", "yield_from_dirty", "yield_to_worst",
]
