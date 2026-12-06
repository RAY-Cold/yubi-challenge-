"""Micro + batch benchmarks and float-vs-50-digit numerical parity audit."""

from __future__ import annotations

import os
import platform
import random
import statistics
import sys
import time
from datetime import timedelta
from decimal import Decimal

from .bond import Bond, TermSheetError
from .engine import EngineConfig, digest, run_batch
from .generator import random_term_sheet
from .pricing import PricingError, build_context, dirty_price, yield_from_dirty
from .reference import dirty_price_exact


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1)))))
    return xs[k]


def _summ(ns: list[int]) -> dict:
    us = [x / 1000 for x in ns]
    return {"n": len(us), "p50_us": round(_pct(us, 50), 2), "p95_us": round(_pct(us, 95), 2),
            "p99_us": round(_pct(us, 99), 2), "mean_us": round(statistics.fmean(us), 2)}


def _cases(n: int, seed: int):
    rng = random.Random(seed)
    out = []
    i = 0
    while len(out) < n:
        ts = random_term_sheet(rng, i)
        i += 1
        try:
            b = Bond.from_dict(ts)
        except TermSheetError:
            continue
        last = b.maturity_date - timedelta(days=10)
        if last <= b.issue_date:
            continue
        settle = b.issue_date + timedelta(days=rng.randrange((last - b.issue_date).days))
        out.append((b, settle, round(rng.uniform(0.01, 0.15), 6)))
    return out


def micro(n: int = 3000, seed: int = 11) -> dict:
    cases = _cases(n, seed)
    t_cold, t_ctx, t_px, t_yld, nflows = [], [], [], [], []
    max_rt = 0.0
    pc = time.perf_counter_ns
    for b, s, y in cases:
        a = pc(); build_context(b, s); t_cold.append(pc() - a)       # first quote: lazy per-bond setup
        a = pc(); ctx = build_context(b, s); t_ctx.append(pc() - a)  # steady state: per-quote cost
        a = pc(); p = dirty_price(ctx, y); t_px.append(pc() - a)
        a = pc(); y2 = yield_from_dirty(ctx, p); t_yld.append(pc() - a)
        max_rt = max(max_rt, abs(y2 - y))
        nflows.append(len(ctx.flows))
    return {"bond_first_quote_setup": _summ(t_cold), "build_context": _summ(t_ctx), "price_from_yield": _summ(t_px), "yield_from_price": _summ(t_yld),
            "mean_remaining_flows": round(statistics.fmean(nflows), 1),
            "max_yield_roundtrip_error": max_rt}


def parity(n: int = 500, seed: int = 23) -> dict:
    worst = Decimal(0)
    worst_rel = Decimal(0)
    for b, s, y in _cases(n, seed):
        ctx = build_context(b, s)
        fast = Decimal(dirty_price(ctx, y))
        ref = dirty_price_exact(ctx, Decimal(y))
        d = abs(fast - ref)
        worst = max(worst, d)
        worst_rel = max(worst_rel, d / ref)
    return {"cases": n, "max_abs_error_per_100": f"{worst:.3E}", "max_rel_error": f"{worst_rel:.3E}"}


def batch(n_bonds: int = 4000, quotes_per_bond: int = 5, seed: int = 99) -> dict:
    import tempfile
    from pathlib import Path
    from .engine import load_inputs
    from .generator import generate

    with tempfile.TemporaryDirectory() as tmp:
        generate(Path(tmp), n_bonds, quotes_per_bond, seed, with_edges=True)
        sheets, quotes, curve, _ = load_inputs(Path(tmp))
    res = {"quotes": len(quotes)}
    hashes = set()
    for w in sorted({1, min(4, os.cpu_count() or 1)}):
        t = time.perf_counter()
        rows = run_batch(sheets, quotes, curve, EngineConfig(workers=w))
        dt = time.perf_counter() - t
        hashes.add(digest(rows))
        res[f"workers_{w}"] = {"seconds": round(dt, 3), "quotes_per_sec": round(len(quotes) / dt, 1),
                               "errors": sum(r["status"] != "OK" for r in rows)}
    res["identical_output_across_worker_counts"] = len(hashes) == 1
    return res


def environment() -> dict:
    return {"python": sys.version.split()[0], "platform": platform.platform(),
            "machine": platform.machine(), "cpu_count": os.cpu_count()}


def run_all(quick: bool = False) -> dict:
    return {
        "environment": environment(),
        "micro": micro(1000 if quick else 3000),
        "parity": parity(200 if quick else 500),
        "batch": batch(1000 if quick else 4000),
    }


__all__ = ["run_all", "micro", "parity", "batch", "PricingError"]
