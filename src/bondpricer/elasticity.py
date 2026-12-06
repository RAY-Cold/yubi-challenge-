"""Price elasticity of investor demand for a bond issue (primary book-building).

An investor bid is ``(amount, min_yield)``: the investor buys ``amount`` if the
issue is offered at a yield >= ``min_yield`` (equivalently a price <= the price
implied by ``min_yield``). Aggregating bids gives a cumulative demand curve
``Q(y)``; the pricing engine maps every yield to a price ``P(y)``, so we get the
price-demand curve ``Q(P)`` and its elasticity::

    E = (dQ / Q) / (dP / P)        (law of demand => E <= 0)

Reported metrics
* clearing (cut-off) yield for a target issue size (uniform-price allocation)
* subscription ratio (book / issue size)
* arc elasticity (midpoint formula) between the clearing level and the next
  demand level below it
* constant-elasticity fit: OLS slope of ln Q on ln P over all book levels
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable, Mapping

from .bond import Bond
from .pricing import build_context, dirty_price


class BookError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Bid:
    investor: str
    amount: float
    min_yield: float

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Bid":
        amt = float(raw["amount"])
        y = float(raw["min_yield"])
        if not (math.isfinite(amt) and amt > 0):
            raise BookError(f"bid amount must be positive: {raw}")
        if not (math.isfinite(y) and -0.5 < y < 1.0):
            raise BookError(f"bid min_yield out of range: {raw}")
        return cls(str(raw.get("investor", "?")), amt, y)


def demand_at(bids: Iterable[Bid], y: float) -> float:
    return math.fsum(b.amount for b in bids if b.min_yield <= y + 1e-12)


def arc_elasticity(q1: float, p1: float, q2: float, p2: float) -> float | None:
    if p1 == p2 or (q1 + q2) == 0:
        return None
    return ((q2 - q1) / ((q1 + q2) / 2)) / ((p2 - p1) / ((p1 + p2) / 2))


@dataclass(frozen=True)
class BookReport:
    bond_id: str
    issue_size: float
    total_demand: float
    subscription_ratio: float
    clearing_yield: float | None
    clearing_clean_price: float | None
    arc_elasticity: float | None
    fitted_elasticity: float | None
    levels: tuple[tuple[float, float, float], ...]   # (yield, price, cumulative demand)


def analyse_book(bond: Bond, bids: list[Bid], issue_size: float, settle: date | None = None) -> BookReport:
    if issue_size <= 0:
        raise BookError("issue_size must be positive")
    if not bids:
        raise BookError("empty order book")
    settle = settle or bond.issue_date
    ctx = build_context(bond, settle)
    acc = ctx.accrued_f
    ys = sorted({b.min_yield for b in bids})
    levels = []
    for y in ys:
        levels.append((y, dirty_price(ctx, y) - acc, demand_at(bids, y)))
    total = levels[-1][2]

    clearing = next((lv for lv in levels if lv[2] >= issue_size), None)
    arc = None
    if clearing is not None:
        idx = levels.index(clearing)
        if idx > 0:
            y0, p0, q0 = levels[idx - 1]
            _, p1, q1 = clearing
            arc = arc_elasticity(q0, p0, q1, p1)

    fitted = None
    pts = [(math.log(p), math.log(q)) for _, p, q in levels if p > 0 and q > 0]
    if len(pts) >= 2:
        mx = math.fsum(x for x, _ in pts) / len(pts)
        my = math.fsum(v for _, v in pts) / len(pts)
        sxx = math.fsum((x - mx) ** 2 for x, _ in pts)
        if sxx > 0:
            fitted = math.fsum((x - mx) * (v - my) for x, v in pts) / sxx

    return BookReport(
        bond_id=bond.bond_id,
        issue_size=issue_size,
        total_demand=total,
        subscription_ratio=total / issue_size,
        clearing_yield=clearing[0] if clearing else None,
        clearing_clean_price=clearing[1] if clearing else None,
        arc_elasticity=arc,
        fitted_elasticity=fitted,
        levels=tuple(levels),
    )
