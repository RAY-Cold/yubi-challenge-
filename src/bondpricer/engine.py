"""Batch pricing engine: load market data + term sheets, price quotes, emit results.

Design points
* Fault isolation: a bad term sheet or quote yields an ``ERROR`` row, never a crash.
* Determinism: rows are emitted in input order, numbers are rounded half-even at
  the output boundary, and a SHA-256 digest of the canonical output is reported.
  Output is bit-identical for any worker count (each quote is independent and
  per-quote arithmetic has a fixed evaluation order).
* Throughput: bonds are parsed/validated once per worker process and their
  schedules + exact cash flows are cached; quotes are dispatched in chunks.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Sequence

from .bond import Bond, TermSheetError, to_fraction
from .curve import ZeroCurve, flow_times, key_rate_durations, price_from_curve, z_spread
from .dates import parse_date
from .elasticity import Bid, analyse_book
from .pricing import analytics, build_context, yield_to_worst
from .reference import dirty_price_exact, quantize

QUOTE_TYPES = ("clean_price", "yield", "curve")

RESULT_FIELDS = (
    "quote_id", "bond_id", "status", "quote_type", "trade_date", "settlement_date",
    "clean_price", "dirty_price", "accrued_interest", "ytm", "yield_to_worst", "worst_date",
    "macaulay_duration",
    "modified_duration", "convexity", "dv01", "z_spread_bp", "curve_dirty_price",
    "face_amount", "settlement_amount", "ex_coupon", "next_coupon_date", "error",
)


@dataclass(frozen=True)
class EngineConfig:
    workers: int = 1
    chunk_size: int = 256
    exact: bool = False


# ------------------------------------------------------------------ helpers
def _fmt(x: Any, places: int) -> str:
    return format(quantize(x, places), "f")


def _load_bonds(term_sheets: Sequence[dict]) -> tuple[dict[str, Bond], dict[str, str]]:
    bonds: dict[str, Bond] = {}
    errors: dict[str, str] = {}
    for raw in term_sheets:
        bid = str(raw.get("bond_id", "?"))
        if bid in bonds or bid in errors:
            errors[bid] = "duplicate bond_id"
            bonds.pop(bid, None)
            continue
        try:
            bonds[bid] = Bond.from_dict(raw)
        except (TermSheetError, ValueError) as exc:
            errors[bid] = f"invalid term sheet: {exc}"
    return bonds, errors


def price_quote(bond: Bond, q: dict, curve: ZeroCurve | None, exact: bool = False) -> dict[str, str]:
    row = {k: "" for k in RESULT_FIELDS}
    row.update(quote_id=str(q.get("quote_id", "")), bond_id=bond.bond_id,
               quote_type=str(q.get("quote_type", "")))
    qt = row["quote_type"]
    if qt not in QUOTE_TYPES:
        raise ValueError(f"unknown quote_type {qt!r}")
    trade = parse_date(q["trade_date"])
    settle = parse_date(q["settlement_date"]) if q.get("settlement_date") else bond.settlement_date(trade)
    face = to_fraction(q.get("face_amount") or 100, "face_amount")
    if face <= 0:
        raise ValueError("face_amount must be positive")
    ctx = build_context(bond, settle)
    cflows = flow_times(bond, settle, ctx) if curve is not None else None

    if qt == "clean_price":
        clean = float(q["value"])
        a = analytics(bond, settle, clean_price=clean, ctx=ctx)
    elif qt == "yield":
        a = analytics(bond, settle, ytm=float(q["value"]), ctx=ctx)
    else:
        if curve is None:
            raise ValueError("curve quote but no curve supplied")
        spread = float(q.get("value") or 0.0) / 1e4   # value = z-spread in bp
        dirty = price_from_curve(bond, settle, curve, spread, flows=cflows)
        a = analytics(bond, settle, clean_price=dirty - ctx.accrued_f, ctx=ctx)

    accrued_exact: Fraction = ctx.accrued
    if exact and qt != "clean_price":
        dirty_dec = dirty_price_exact(ctx, a.ytm)
        clean_dec = dirty_dec - (Decimal(accrued_exact.numerator) / Decimal(accrued_exact.denominator))
        clean_out, dirty_out = clean_dec, dirty_dec
    else:
        clean_out, dirty_out = a.clean_price, a.dirty_price

    # Consideration: (clean rounded to 6dp + exact accrued) * face / 100, to 2dp.
    clean_r = Fraction(quantize(clean_out, 6))
    consideration = (clean_r + accrued_exact) * face / 100

    ytw, worst = yield_to_worst(bond, settle, a.dirty_price, ytm=a.ytm)
    row.update(
        status="OK",
        yield_to_worst=_fmt(ytw, 8),
        worst_date=worst.isoformat(),
        trade_date=trade.isoformat(),
        settlement_date=settle.isoformat(),
        clean_price=_fmt(clean_out, 6),
        dirty_price=_fmt(dirty_out, 6),
        accrued_interest=_fmt(accrued_exact, 6),
        ytm=_fmt(a.ytm, 8),
        macaulay_duration=_fmt(a.macaulay_duration, 6),
        modified_duration=_fmt(a.modified_duration, 6),
        convexity=_fmt(a.convexity, 6),
        dv01=_fmt(a.dv01, 8),
        face_amount=_fmt(face, 2),
        settlement_amount=_fmt(consideration, 2),
        ex_coupon=str(a.ex_coupon).lower(),
        next_coupon_date=a.next_coupon_date.isoformat(),
    )
    if curve is not None:
        try:
            row["curve_dirty_price"] = _fmt(price_from_curve(bond, settle, curve, flows=cflows), 6)
            zs = z_spread(bond, settle, curve, a.dirty_price, flows=cflows)
            row["z_spread_bp"] = _fmt(zs * 1e4, 4)
            krds, eff = key_rate_durations(curve, cflows, zs)
            row["_krd"] = [_fmt(k, 6) for k in krds] + [_fmt(eff, 6)]   # side output, not in results.csv
        except ValueError as exc:
            row["error"] = f"z-spread: {exc}"
    return row


# ------------------------------------------------------- worker plumbing
_W_BONDS: dict[str, Bond] = {}
_W_ERRS: dict[str, str] = {}
_W_CURVE: ZeroCurve | None = None
_W_EXACT = False


def _init_worker(term_sheets: list[dict], curve_raw: dict | None, exact: bool) -> None:
    global _W_BONDS, _W_ERRS, _W_CURVE, _W_EXACT
    _W_BONDS, _W_ERRS = _load_bonds(term_sheets)
    _W_CURVE = ZeroCurve.from_dict(curve_raw) if curve_raw else None
    _W_EXACT = exact


def _error_row(q: dict, msg: str) -> dict[str, str]:
    row = {k: "" for k in RESULT_FIELDS}
    row.update(quote_id=str(q.get("quote_id", "")), bond_id=str(q.get("bond_id", "")),
               quote_type=str(q.get("quote_type", "")), trade_date=str(q.get("trade_date", "")),
               status="ERROR", error=msg)
    return row


def _price_chunk(quotes: list[dict]) -> list[dict[str, str]]:
    out = []
    for q in quotes:
        bid = str(q.get("bond_id", ""))
        bond = _W_BONDS.get(bid)
        if bond is None:
            out.append(_error_row(q, _W_ERRS.get(bid, f"unknown bond_id {bid!r}")))
            continue
        try:
            out.append(price_quote(bond, q, _W_CURVE, _W_EXACT))
        except (ValueError, KeyError, ArithmeticError) as exc:
            msg = str(exc) if not isinstance(exc, KeyError) else f"missing field {exc.args[0]!r}"
            out.append(_error_row(q, msg))
    return out


def run_batch(term_sheets: list[dict], quotes: list[dict], curve_raw: dict | None,
              cfg: EngineConfig = EngineConfig()) -> list[dict[str, str]]:
    chunks = [quotes[i:i + cfg.chunk_size] for i in range(0, len(quotes), cfg.chunk_size)]
    if cfg.workers <= 1 or len(chunks) <= 1:
        _init_worker(term_sheets, curve_raw, cfg.exact)
        return [r for ch in chunks for r in _price_chunk(ch)]
    with ProcessPoolExecutor(max_workers=cfg.workers, initializer=_init_worker,
                             initargs=(term_sheets, curve_raw, cfg.exact)) as ex:
        return [r for res in ex.map(_price_chunk, chunks) for r in res]   # map keeps order


def digest(rows: Iterable[dict[str, str]]) -> str:
    h = hashlib.sha256()
    for r in rows:
        h.update(json.dumps([r[k] for k in RESULT_FIELDS], separators=(",", ":")).encode())
        h.update(b"\n")
    return h.hexdigest()


# ------------------------------------------------------------------- I/O
def load_inputs(data_dir: Path) -> tuple[list[dict], list[dict], dict | None, list[dict]]:
    term_sheets = json.loads((data_dir / "term_sheets.json").read_text())
    with open(data_dir / "quotes.csv", newline="") as fh:
        quotes = list(csv.DictReader(fh))
    curve_path = data_dir / "curve.json"
    curve = json.loads(curve_path.read_text()) if curve_path.exists() else None
    books_path = data_dir / "order_books.json"
    books = json.loads(books_path.read_text()) if books_path.exists() else []
    return term_sheets, quotes, curve, books


def write_results(rows: list[dict[str, str]], out_dir: Path, curve_raw: dict | None = None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "results.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=RESULT_FIELDS, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    if curve_raw:
        tenors = [f"krd_{t:g}y" for t in ZeroCurve.from_dict(curve_raw).tenors]
        with open(out_dir / "curve_risk.csv", "w", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["quote_id", "bond_id", *tenors, "effective_duration"])
            for r in rows:
                if r.get("_krd"):
                    w.writerow([r["quote_id"], r["bond_id"], *r["_krd"]])


def run_books(term_sheets: list[dict], books: list[dict]) -> list[dict]:
    bonds, errs = _load_bonds(term_sheets)
    out = []
    for book in books:
        bid = book.get("bond_id")
        try:
            if bid not in bonds:
                raise ValueError(errs.get(bid, f"unknown bond_id {bid!r}"))
            bond = bonds[bid]
            bids = [Bid.from_dict(b) for b in book["bids"]]
            rep = analyse_book(bond, bids, float(book["issue_size"]))
            out.append({
                "bond_id": bid, "status": "OK",
                "issue_size": rep.issue_size, "total_demand": rep.total_demand,
                "subscription_ratio": round(rep.subscription_ratio, 4),
                "clearing_yield": rep.clearing_yield,
                "clearing_clean_price": None if rep.clearing_clean_price is None
                else float(quantize(rep.clearing_clean_price, 6)),
                "arc_elasticity": None if rep.arc_elasticity is None else round(rep.arc_elasticity, 4),
                "fitted_elasticity": None if rep.fitted_elasticity is None else round(rep.fitted_elasticity, 4),
                "levels": [[y, float(quantize(p, 6)), q] for y, p, q in rep.levels],
            })
        except (ValueError, KeyError) as exc:
            out.append({"bond_id": bid, "status": "ERROR", "error": str(exc)})
    return out


def run_pipeline(data_dir: Path, out_dir: Path, cfg: EngineConfig) -> dict:
    t0 = time.perf_counter()
    term_sheets, quotes, curve, books = load_inputs(data_dir)
    t1 = time.perf_counter()
    rows = run_batch(term_sheets, quotes, curve, cfg)
    t2 = time.perf_counter()
    write_results(rows, out_dir, curve)
    book_rows = run_books(term_sheets, books)
    (out_dir / "order_book_analysis.json").write_text(json.dumps(book_rows, indent=2))
    ok = sum(r["status"] == "OK" for r in rows)
    summary = {
        "input_dir": str(data_dir),
        "bonds": len(term_sheets),
        "quotes": len(quotes),
        "priced_ok": ok,
        "errors": len(rows) - ok,
        "workers": cfg.workers,
        "exact_mode": cfg.exact,
        "load_seconds": round(t1 - t0, 4),
        "pricing_seconds": round(t2 - t1, 4),
        "quotes_per_second": round(len(quotes) / (t2 - t1), 1) if t2 > t1 else None,
        "results_sha256": digest(rows),
        "order_books": len(book_rows),
        "cpu_count": os.cpu_count(),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary
