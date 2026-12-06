"""Engine (fault isolation, determinism), curve and order-book elasticity tests."""

import csv
import json
import math
from fractions import Fraction
from datetime import date
from pathlib import Path

import pytest

from bondpricer.bond import Bond
from bondpricer.curve import CurveError, ZeroCurve, price_from_curve
from bondpricer.elasticity import Bid, BookError, analyse_book, arc_elasticity
from bondpricer.engine import EngineConfig, digest, load_inputs, run_batch, run_books, run_pipeline
from bondpricer.generator import default_curve, edge_case_quotes, edge_case_term_sheets, generate

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    generate(d, 120, 3, seed=2024)
    return load_inputs(d)


def test_fault_isolation_bad_rows_do_not_break_batch(dataset):
    sheets, quotes, curve, _ = dataset
    rows = run_batch(sheets, quotes, curve)
    assert len(rows) == len(quotes)                         # one row per quote, same order
    assert [r["quote_id"] for r in rows] == [q["quote_id"] for q in quotes]
    by_id = {r["quote_id"]: r for r in rows}
    assert by_id["E9"]["status"] == "ERROR" and "1000%" in by_id["E9"]["error"]
    assert by_id["E10"]["status"] == "ERROR" and "invalid term sheet" in by_id["E10"]["error"]
    assert by_id["E11"]["status"] == "ERROR" and "unknown bond_id" in by_id["E11"]["error"]
    assert by_id["E12"]["status"] == "ERROR"
    ok = [r for r in rows if r["status"] == "OK"]
    assert len(ok) >= 0.98 * (len(rows) - 4)


def test_output_is_bit_identical_across_runs_and_worker_counts(dataset):
    sheets, quotes, curve, _ = dataset
    h1 = digest(run_batch(sheets, quotes, curve, EngineConfig(workers=1)))
    h2 = digest(run_batch(sheets, quotes, curve, EngineConfig(workers=1)))
    h3 = digest(run_batch(sheets, quotes, curve, EngineConfig(workers=2, chunk_size=37)))
    assert h1 == h2 == h3


def test_settlement_amount_and_rounding(dataset):
    sheets, quotes, curve, _ = dataset
    rows = {r["quote_id"]: r for r in run_batch(sheets, quotes, curve)}
    r = rows["E7"]  # 1 crore face, clean 100.15
    assert r["clean_price"] == "100.150000"
    # accrued must be the *exact* rational (6.79 * 60/360), not the 6dp display value:
    # 1e7 face x 1e-6 display rounding would already move the amount by ~0.03 INR.
    acc = Fraction(679, 100) * Fraction(60, 360)
    assert r["accrued_interest"] == "1.131667"
    expected = (Fraction("100.15") + acc) * 10**7 / 100
    assert r["settlement_amount"] == "10128166.67" and abs(Fraction(r["settlement_amount"]) - expected) < Fraction(1, 200)
    assert r["ex_coupon"] == "false"
    assert rows["E5"]["ex_coupon"] == "true" and float(rows["E5"]["accrued_interest"]) < 0


def test_duplicate_bond_ids_are_rejected():
    sheets = edge_case_term_sheets()[:1] * 2
    rows = run_batch(sheets, edge_case_quotes()[:1], None)
    assert rows[0]["status"] == "ERROR" and "duplicate" in rows[0]["error"]


def test_pipeline_writes_outputs(tmp_path):
    out = tmp_path / "out"
    summary = run_pipeline(ROOT / "data" / "sample", out, EngineConfig())
    assert summary["priced_ok"] > 0
    with open(out / "results.csv") as fh:
        assert len(list(csv.DictReader(fh))) == summary["quotes"]
    books = json.loads((out / "order_book_analysis.json").read_text())
    assert {b["bond_id"] for b in books} == {"EDGE-GSEC", "EDGE-LEAP-EOM"}


def test_exact_mode_agrees_with_fast_mode(dataset):
    sheets, quotes, curve, _ = dataset
    fast = {r["quote_id"]: r for r in run_batch(sheets, quotes, curve)}
    exact = {r["quote_id"]: r for r in run_batch(sheets, quotes, curve, EngineConfig(exact=True))}
    for qid, r in fast.items():
        if r["status"] == "OK":
            assert abs(float(r["dirty_price"]) - float(exact[qid]["dirty_price"])) <= 2e-6


# --------------------------------------------------------------------------- curve
def test_curve_validation():
    with pytest.raises(CurveError):
        ZeroCurve((1.0, 0.5), (0.05, 0.05))
    with pytest.raises(CurveError):
        ZeroCurve((1.0,), (float("nan"),))
    with pytest.raises(CurveError):
        ZeroCurve((1.0,), (0.05,), interpolation="cubic")


def test_curve_interpolation_hits_pillars_and_is_flat_outside():
    c = ZeroCurve.from_dict(default_curve())
    for t, r in zip(c.tenors, c.rates):
        assert c.zero_rate(t) == pytest.approx(r, abs=1e-15)
    assert c.zero_rate(0.01) == c.rates[0] and c.zero_rate(50) == c.rates[-1]
    assert all(f > 0 for f in c.forward_rates())
    assert c.df(0) == 1.0


def test_flat_curve_matches_continuous_yield():
    b = Bond.from_dict({"bond_id": "Z", "issue_date": "2024-06-15", "maturity_date": "2029-06-15",
                        "coupon_rate": 0, "frequency": 0, "day_count": "ACT/365F",
                        "business_day_convention": "UNADJUSTED"})
    flat = ZeroCurve((1.0, 10.0), (0.06, 0.06))
    s = date(2025, 6, 15)
    t = (date(2029, 6, 15) - s).days / 365
    assert price_from_curve(b, s, flat) == pytest.approx(100 * math.exp(-0.06 * t), rel=1e-14)


# --------------------------------------------------------------------------- book
def test_order_book_clearing_and_elasticity_sign():
    sheets = edge_case_term_sheets()
    books = run_books(sheets, json.loads(json.dumps(
        __import__("bondpricer.generator", fromlist=["x"]).sample_order_books())))
    gsec = next(b for b in books if b["bond_id"] == "EDGE-GSEC")
    assert gsec["clearing_yield"] == 0.0679 and gsec["clearing_clean_price"] == pytest.approx(100.0, abs=1e-6)
    assert gsec["arc_elasticity"] < 0 and gsec["fitted_elasticity"] < 0      # law of demand
    under = next(b for b in books if b["bond_id"] == "EDGE-LEAP-EOM")
    assert under["clearing_yield"] is None and under["subscription_ratio"] < 1


def test_book_input_validation():
    b = Bond.from_dict(edge_case_term_sheets()[0])
    with pytest.raises(BookError):
        analyse_book(b, [], 100)
    with pytest.raises(BookError):
        Bid.from_dict({"amount": -1, "min_yield": 0.07})
    with pytest.raises(BookError):
        analyse_book(b, [Bid("a", 1.0, 0.07)], 0)
    assert arc_elasticity(1, 100, 1, 100) is None
