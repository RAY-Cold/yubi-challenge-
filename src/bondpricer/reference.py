"""Independent high-precision reference pricer (50 significant digits).

Uses the *exact* rational cash flows and times from the context and evaluates
the discounting with ``decimal`` at 50 digits. The test-suite asserts that the
float64 fast path agrees with this reference (numerical parity invariant), and
``bondpricer run --exact`` uses it for settlement-grade figures.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction

from .pricing import PricingContext

PREC = 50


def _dec(x: Fraction) -> Decimal:
    return Decimal(x.numerator) / Decimal(x.denominator)


def dirty_price_exact(ctx: PricingContext, y: Decimal | str | float) -> Decimal:
    with localcontext() as c:
        c.prec = PREC
        y = Decimal(str(y)) if not isinstance(y, Decimal) else y
        base = Decimal(1) + y / Decimal(ctx.f)
        if base <= 0:
            raise ValueError("compounding base must be positive")
        lnb = base.ln()
        total = Decimal(0)
        for fl in ctx.flows:
            total += _dec(fl.amount) * (-(_dec(fl.t)) * lnb).exp()
        return +total


def quantize(x: Fraction | Decimal | float, places: int) -> Decimal:
    """Round half-to-even at the output boundary (banker's rounding)."""
    with localcontext() as c:
        c.prec = PREC
        if isinstance(x, Fraction):
            d = _dec(x)
        elif isinstance(x, float):
            d = Decimal(x)          # exact binary value, no repr() round-trip
        else:
            d = x
        return d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
