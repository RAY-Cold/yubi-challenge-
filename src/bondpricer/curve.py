"""Zero-coupon discount curve, curve pricing and Z-spread."""

from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping

from .bond import Bond
from .pricing import PricingContext, PricingError, build_context


class CurveError(ValueError):
    pass


@dataclass(frozen=True)
class ZeroCurve:
    """Continuously-compounded zero curve on ACT/365F year fractions.

    Interpolation: ``linear_zero`` (linear in zero rate) or ``log_linear_df``
    (piecewise-constant forwards - never produces negative forwards between
    pillars if the pillar DFs are decreasing). Flat extrapolation in zero rate.
    """

    tenors: tuple[float, ...]
    rates: tuple[float, ...]
    interpolation: str = "log_linear_df"
    name: str = "curve"

    def __post_init__(self) -> None:
        if len(self.tenors) != len(self.rates) or not self.tenors:
            raise CurveError("curve needs matching, non-empty tenors and rates")
        if any(t <= 0 or not math.isfinite(t) for t in self.tenors):
            raise CurveError("curve tenors must be positive and finite")
        if any(b <= a for a, b in zip(self.tenors, self.tenors[1:])):
            raise CurveError("curve tenors must be strictly increasing")
        if any(not math.isfinite(r) or abs(r) > 1.0 for r in self.rates):
            raise CurveError("curve rates must be finite decimals in [-100%, 100%]")
        if self.interpolation not in ("linear_zero", "log_linear_df"):
            raise CurveError(f"unknown interpolation {self.interpolation!r}")

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ZeroCurve":
        pts = sorted((float(p["tenor_years"]), float(p["zero_rate"])) for p in raw["points"])
        return cls(tuple(t for t, _ in pts), tuple(r for _, r in pts),
                   raw.get("interpolation", "log_linear_df"), raw.get("name", "curve"))

    def zero_rate(self, t: float) -> float:
        ts, rs = self.tenors, self.rates
        if t <= ts[0]:
            return rs[0]
        if t >= ts[-1]:
            return rs[-1]
        i = bisect_left(ts, t)
        t0, t1, r0, r1 = ts[i - 1], ts[i], rs[i - 1], rs[i]
        w = (t - t0) / (t1 - t0)
        if self.interpolation == "linear_zero":
            return r0 + w * (r1 - r0)
        # log-linear in DF: ln DF(t) = (1-w) ln DF(t0) + w ln DF(t1)
        return ((1 - w) * r0 * t0 + w * r1 * t1) / t

    def df(self, t: float) -> float:
        if t < 0:
            raise CurveError("negative time")
        return math.exp(-self.zero_rate(t) * t)

    def lndf_sensitivities(self, t: float) -> tuple[tuple[int, float], ...]:
        """Exact partials d ln DF(t) / d r_i for the (at most two) pillars that set DF(t).

        log_linear_df: ln DF = -[(1-w) r0 t0 + w r1 t1]  ->  (-(1-w) t0, -w t1)
        linear_zero:   ln DF = -[r0 + w (r1 - r0)] t      ->  (-(1-w) t, -w t)
        flat ends:     ln DF = -r t                       ->  (-t)
        In every case the partials sum to -t, so a parallel shift is the sum of the
        pillar shifts (sum of key-rate durations == parallel duration, exactly).
        """
        ts = self.tenors
        if t <= ts[0]:
            return ((0, -t),)
        if t >= ts[-1]:
            return ((len(ts) - 1, -t),)
        i = bisect_left(ts, t)
        t0, t1 = ts[i - 1], ts[i]
        w = (t - t0) / (t1 - t0)
        if self.interpolation == "linear_zero":
            return ((i - 1, -(1 - w) * t), (i, -w * t))
        return ((i - 1, -(1 - w) * t0), (i, -w * t1))

    def forward_rates(self) -> list[float]:
        """Instantaneous-forward proxies between pillars (for arbitrage checks)."""
        out = []
        prev_t, prev_lndf = 0.0, 0.0
        for t, r in zip(self.tenors, self.rates):
            out.append((prev_lndf - (-r * t)) / (t - prev_t))
            prev_t, prev_lndf = t, -r * t
        return out


def flow_times(bond: Bond, settle: date, ctx: PricingContext | None = None) -> tuple[list[float], list[float]]:
    """(ACT/365F year fractions to each *payment* date, cash flows). Computed once per quote
    and shared by curve pricing, Z-spread and key-rate durations.
    PRECEDING-type conventions can pull a payment onto/before settlement: t = 0 then."""
    ctx = ctx or build_context(bond, settle)
    times = [max(0, (fl.pay_date - settle).days) / 365.0 for fl in ctx.flows]  # int/int: correctly rounded
    return times, list(ctx.cf)


def price_from_curve(bond: Bond, settle: date, curve: ZeroCurve, z_spread: float = 0.0,
                     ctx: PricingContext | None = None,
                     flows: tuple[list[float], list[float]] | None = None) -> float:
    """Dirty price per 100 face discounting each flow on its *payment* date."""
    times, cfs = flows or flow_times(bond, settle, ctx)
    return sum(c * curve.df(t) * math.exp(-z_spread * t) for t, c in zip(times, cfs))


def z_spread(bond: Bond, settle: date, curve: ZeroCurve, dirty: float,
             lo: float = -0.5, hi: float = 2.0, tol: float = 1e-12,
             ctx: PricingContext | None = None,
             flows: tuple[list[float], list[float]] | None = None) -> float:
    """Constant continuously-compounded spread over the curve that reprices ``dirty``."""
    times, cfs = flows or flow_times(bond, settle, ctx)
    if not any(t > 0 for t in times):
        # e.g. PRECEDING moved the last payment onto the settlement date: the price no
        # longer depends on the spread, so any spread "solves" it -> report undefined.
        raise PricingError(f"{bond.bond_id}: z-spread undefined (no cash flow after settlement)")
    base = [c * curve.df(t) for t, c in zip(times, cfs)]

    def f(s: float) -> tuple[float, float]:
        v = d = 0.0
        for t, b in zip(times, base):
            e = b * math.exp(-s * t)
            v += e
            d -= t * e
        return v - dirty, d

    flo, _ = f(lo)
    fhi, _ = f(hi)
    if flo < 0 or fhi > 0:
        raise PricingError(f"{bond.bond_id}: z-spread outside [{lo}, {hi}]")
    s = 0.0 if lo < 0 < hi else (lo + hi) / 2
    for _ in range(200):
        v, d = f(s)
        if abs(v) <= tol * max(1.0, dirty):
            return s
        if v > 0:
            lo = s
        else:
            hi = s
        s_new = s - v / d if d else (lo + hi) / 2
        if not (lo < s_new < hi):
            s_new = (lo + hi) / 2
        if hi - lo < 1e-15:
            return s_new
        s = s_new
    raise PricingError(f"{bond.bond_id}: z-spread did not converge")  # pragma: no cover


def bumped(curve: ZeroCurve, index: int | None, bump: float) -> ZeroCurve:
    """Copy of ``curve`` with one pillar (or every pillar if ``index`` is None) shifted."""
    rates = tuple(r + bump if index is None or k == index else r for k, r in enumerate(curve.rates))
    return ZeroCurve(curve.tenors, rates, curve.interpolation, curve.name)


def key_rate_durations(curve: ZeroCurve, flows: tuple[list[float], list[float]],
                       z: float = 0.0) -> tuple[list[float], float]:
    """Key-rate durations: price sensitivity to each curve pillar alone, analytically.

    ``KRD_i = -(1/P) dP/dr_i = -(1/P) sum_k PV_k * d ln DF(t_k)/d r_i`` - one pass over
    the cash flows instead of 2 x pillars full repricings (24x fewer curve evaluations
    on an 11-pillar curve). Cross-checked against central finite differences
    (``key_rate_durations_fd``) in the tests. Returns ``(krds, parallel_duration)``.
    """
    times, cfs = flows
    krd = [0.0] * len(curve.tenors)
    p = 0.0
    for t, c in zip(times, cfs):
        pv = c * curve.df(t) * math.exp(-z * t)
        p += pv
        for i, d in curve.lndf_sensitivities(t):
            krd[i] -= pv * d
    if p <= 0:
        raise PricingError("non-positive curve price")
    krd = [k / p for k in krd]
    return krd, math.fsum(krd)


def key_rate_durations_fd(curve: ZeroCurve, flows: tuple[list[float], list[float]], z: float = 0.0,
                          bump: float = 1e-4) -> tuple[list[float], float]:
    """Reference implementation by bump-and-reprice (central differences)."""
    times, cfs = flows

    def pv(c: ZeroCurve) -> float:
        return sum(cf * c.df(t) * math.exp(-z * t) for t, cf in zip(times, cfs))

    p0 = pv(curve)
    krds = [(pv(bumped(curve, i, -bump)) - pv(bumped(curve, i, bump))) / (2 * bump * p0)
            for i in range(len(curve.tenors))]
    eff = (pv(bumped(curve, None, -bump)) - pv(bumped(curve, None, bump))) / (2 * bump * p0)
    return krds, eff
