"""Smoke tests for the CLI and benchmark harness (small sizes)."""

import json

from bondpricer import bench
from bondpricer.cli import main


def test_cli_generate_and_run(tmp_path, capsys):
    data = tmp_path / "d"
    assert main(["generate", "--out", str(data), "--bonds", "20", "--seed", "5"]) == 0
    assert main(["run", "--data", str(data), "--out", str(tmp_path / "o"), "--exact"]) == 0
    out = capsys.readouterr().out
    assert '"priced_ok"' in out
    summary = json.loads((tmp_path / "o" / "summary.json").read_text())
    assert summary["exact_mode"] is True and len(summary["results_sha256"]) == 64


def test_bench_components_small():
    m = bench.micro(n=50)
    assert m["max_yield_roundtrip_error"] < 1e-9
    p = bench.parity(n=20)
    assert float(p["max_abs_error_per_100"]) < 1e-9
    b = bench.batch(n_bonds=40, quotes_per_bond=2)
    assert b["identical_output_across_worker_counts"] is True
