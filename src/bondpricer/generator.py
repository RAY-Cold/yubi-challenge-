"""Seeded synthetic market-data generator (random term sheets + adversarial cases).

Nothing here feeds the pricer's logic: it only produces *inputs*. The engine is
evaluated on whatever data it is given (out-of-sample sets just use a new seed).
"""

from __future__ import annotations

import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

from .bond import Bond, TermSheetError
from .dates import add_months
from .pricing import analytics, PricingError

DAY_COUNTS = ["30/360", "30E/360", "30E/360 ISDA", "ACT/360", "ACT/365F", "ACT/ACT ISDA", "ACT/ACT ICMA"]
BDCS = ["FOLLOWING", "MODIFIED_FOLLOWING", "PRECEDING", "UNADJUSTED"]
STUBS = ["SHORT_FIRST", "LONG_FIRST", "SHORT_LAST", "LONG_LAST"]


def _rand_date(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randrange((end - start).days + 1))


def random_term_sheet(rng: random.Random, i: int) -> dict:
    freq = rng.choices([1, 2, 4, 12, 0], weights=[3, 6, 3, 1, 1])[0]
    issue = _rand_date(rng, date(2012, 1, 1), date(2026, 6, 30))
    tenor_m = rng.choice([6, 12, 18, 24, 36, 60, 84, 120, 180, 360])
    if rng.random() < 0.6 and freq:
        maturity = add_months(issue, tenor_m)                       # regular schedule
    else:
        maturity = add_months(issue, tenor_m) + timedelta(days=rng.randint(1, 80))  # stub
    dc = rng.choice(DAY_COUNTS if freq else [d for d in DAY_COUNTS if d != "ACT/ACT ICMA"])
    ts = {
        "bond_id": f"BND{i:06d}",
        "issue_date": issue.isoformat(),
        "maturity_date": maturity.isoformat(),
        "coupon_rate": 0 if freq == 0 else round(rng.uniform(0.0, 0.14), 4),
        "frequency": freq,
        "day_count": dc,
        "calendar": rng.choice(["WEEKENDS", "IN"]),
        "business_day_convention": rng.choice(BDCS),
        "stub": rng.choice(STUBS),
        "eom": rng.random() < 0.2,
        "settlement_days": rng.choice([0, 1, 1, 2]),
        "ex_coupon_days": rng.choice([0, 0, 0, 7]),
        "redemption_pct": rng.choice([100, 100, 100, 101.5]),
    }
    if freq and rng.random() < 0.25:
        try:
            ends = [p.accrual_end for p in Bond.from_dict(ts).schedule][:-1]
        except TermSheetError:
            ends = []
        if len(ends) >= 3 and rng.random() < 0.4:
            picks = sorted(rng.sample(ends, 2))
            ts["amortization"] = [{"date": d.isoformat(), "percent": 20} for d in picks]
        elif len(ends) >= 2:   # callable: a few call dates with a declining premium
            picks = sorted(rng.sample(ends, min(3, len(ends))))
            ts["call_schedule"] = [{"date": d.isoformat(), "price": 100 + 0.5 * (len(picks) - k - 1)}
                                   for k, d in enumerate(picks)]
    return ts


def edge_case_term_sheets() -> list[dict]:
    """Hand-picked adversarial conventions (also used by the test-suite)."""
    return [
        {"bond_id": "EDGE-LEAP-EOM", "issue_date": "2024-02-29", "maturity_date": "2034-08-31",
         "coupon_rate": 0.0725, "frequency": 2, "day_count": "ACT/ACT ICMA", "eom": True},
        {"bond_id": "EDGE-LONG-FIRST", "issue_date": "2025-03-10", "maturity_date": "2030-12-15",
         "coupon_rate": 0.0815, "frequency": 4, "day_count": "ACT/ACT ICMA", "stub": "LONG_FIRST"},
        {"bond_id": "EDGE-SHORT-LAST", "issue_date": "2025-01-31", "maturity_date": "2028-03-15",
         "coupon_rate": 0.0675, "frequency": 2, "day_count": "30E/360 ISDA", "stub": "SHORT_LAST"},
        {"bond_id": "EDGE-ZERO", "issue_date": "2024-06-15", "maturity_date": "2029-06-15",
         "coupon_rate": 0, "frequency": 0, "day_count": "ACT/365F"},
        {"bond_id": "EDGE-EXCPN", "issue_date": "2023-05-15", "maturity_date": "2033-05-15",
         "coupon_rate": 0.0710, "frequency": 2, "day_count": "30/360", "ex_coupon_days": 7},
        {"bond_id": "EDGE-AMORT", "issue_date": "2024-04-01", "maturity_date": "2029-04-01",
         "coupon_rate": 0.095, "frequency": 4, "day_count": "ACT/365F",
         "amortization": [{"date": "2026-04-01", "percent": 25}, {"date": "2027-04-01", "percent": 25}]},
        {"bond_id": "EDGE-GSEC", "issue_date": "2024-10-07", "maturity_date": "2034-10-07",
         "coupon_rate": 0.0679, "frequency": 2, "day_count": "30/360", "calendar": "IN",
         "business_day_convention": "FOLLOWING"},
        {"bond_id": "EDGE-CALLABLE", "issue_date": "2024-07-01", "maturity_date": "2034-07-01",
         "coupon_rate": 0.0925, "frequency": 2, "day_count": "ACT/365F",
         "call_schedule": [{"date": "2027-07-01", "price": 101}, {"date": "2029-07-01", "price": 100.5},
                           {"date": "2031-07-01", "price": 100}]},
        {"bond_id": "EDGE-BAD-DATES", "issue_date": "2030-01-01", "maturity_date": "2025-01-01",
         "coupon_rate": 0.07, "frequency": 2, "day_count": "30/360"},
        {"bond_id": "EDGE-BAD-FIRSTCPN", "issue_date": "2025-01-01", "maturity_date": "2030-06-30",
         "coupon_rate": 0.07, "frequency": 2, "day_count": "30/360", "first_coupon_date": "2025-04-17"},
    ]


def edge_case_quotes() -> list[dict]:
    q = [
        ("E1", "EDGE-LEAP-EOM", "2025-02-27", "yield", "0.0712"),
        ("E2", "EDGE-LONG-FIRST", "2025-05-02", "clean_price", "101.25"),
        ("E3", "EDGE-SHORT-LAST", "2028-01-14", "yield", "0.065"),
        ("E4", "EDGE-ZERO", "2026-12-04", "clean_price", "78.40"),
        ("E5", "EDGE-EXCPN", "2026-11-10", "yield", "0.0705"),      # inside ex-coupon window
        ("E6", "EDGE-AMORT", "2026-12-04", "curve", "85"),
        ("E7", "EDGE-GSEC", "2026-12-04", "clean_price", "100.15"),
        ("E8", "EDGE-GSEC", "2026-12-04", "yield", "-0.0050"),        # negative yield
        ("E9", "EDGE-GSEC", "2026-12-04", "clean_price", "0.0001"),   # absurd price -> error row
        ("E10", "EDGE-BAD-DATES", "2026-12-04", "yield", "0.07"),     # invalid term sheet
        ("E11", "UNKNOWN", "2026-12-04", "yield", "0.07"),            # unknown bond
        ("E12", "EDGE-ZERO", "2029-06-14", "yield", "0.07"),          # settles on/after maturity
        ("E13", "EDGE-CALLABLE", "2026-12-04", "clean_price", "104.50"),  # premium callable -> YTW < YTM
        ("E14", "EDGE-CALLABLE", "2026-12-04", "clean_price", "96.00"),   # discount -> worst is maturity
    ]
    return [{"quote_id": a, "bond_id": b, "trade_date": c, "quote_type": d, "value": e, "face_amount": "10000000"}
            for a, b, c, d, e in q]


def default_curve() -> dict:
    pts = [(0.25, 0.0655), (0.5, 0.0660), (1, 0.0668), (2, 0.0675), (3, 0.0680), (5, 0.0688),
           (7, 0.0694), (10, 0.0700), (15, 0.0708), (20, 0.0712), (30, 0.0715)]
    return {"name": "INR-GSEC-ZERO (illustrative)", "interpolation": "log_linear_df",
            "points": [{"tenor_years": t, "zero_rate": r} for t, r in pts]}


def sample_order_books() -> list[dict]:
    return [
        {"bond_id": "EDGE-GSEC", "issue_size": 5_000_000_000,
         "bids": [{"investor": f"INV{k:02d}", "amount": amt, "min_yield": y} for k, (amt, y) in enumerate([
             (500_000_000, 0.0660), (750_000_000, 0.0665), (1_000_000_000, 0.0670),
             (1_250_000_000, 0.0675), (1_500_000_000, 0.0679), (900_000_000, 0.0682),
             (1_100_000_000, 0.0690), (400_000_000, 0.0700)])]},
        {"bond_id": "EDGE-LEAP-EOM", "issue_size": 10_000_000_000,
         "bids": [{"investor": "A", "amount": 1_000_000_000, "min_yield": 0.071},
                  {"investor": "B", "amount": 2_000_000_000, "min_yield": 0.073}]},   # undersubscribed
    ]


def generate(out_dir: Path, n_bonds: int, quotes_per_bond: int, seed: int, with_edges: bool = True) -> dict:
    rng = random.Random(seed)
    sheets: list[dict] = []
    quotes: list[dict] = []
    for i in range(n_bonds):
        ts = random_term_sheet(rng, i)
        sheets.append(ts)
        try:
            bond = Bond.from_dict(ts)
        except TermSheetError:
            continue
        for k in range(quotes_per_bond):
            last = bond.maturity_date - timedelta(days=10)
            if last <= bond.issue_date:
                break
            trade = _rand_date(rng, bond.issue_date, last)
            y = round(rng.uniform(0.02, 0.13), 6)
            kind = rng.choice(["yield", "clean_price", "curve"])
            value = str(y)
            if kind == "clean_price":
                try:
                    value = f"{analytics(bond, bond.settlement_date(trade), ytm=y).clean_price:.6f}"
                except (PricingError, TermSheetError):
                    kind = "yield"
            elif kind == "curve":
                value = str(rng.randint(0, 300))     # z-spread in bp
            quotes.append({"quote_id": f"Q{i:06d}-{k}", "bond_id": ts["bond_id"], "trade_date": trade.isoformat(),
                           "quote_type": kind, "value": value, "face_amount": str(rng.choice([1, 5, 10, 50]) * 100000)})
    if with_edges:
        sheets.extend(edge_case_term_sheets())
        quotes.extend(edge_case_quotes())
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "term_sheets.json").write_text(json.dumps(sheets, indent=1))
    with open(out_dir / "quotes.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["quote_id", "bond_id", "trade_date", "quote_type", "value", "face_amount"],
                           lineterminator="\n")
        w.writeheader()
        w.writerows(quotes)
    (out_dir / "curve.json").write_text(json.dumps(default_curve(), indent=1))
    (out_dir / "order_books.json").write_text(json.dumps(sample_order_books(), indent=1))
    return {"bonds": len(sheets), "quotes": len(quotes), "seed": seed}
