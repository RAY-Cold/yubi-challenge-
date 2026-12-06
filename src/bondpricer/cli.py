"""Command-line entry point: ``python -m bondpricer <command>``."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__
from .bench import run_all
from .engine import EngineConfig, run_pipeline
from .generator import generate


def _print(obj: dict) -> None:
    print(json.dumps(obj, indent=2))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bondpricer", description="Deterministic bond pricing engine")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="price a data directory")
    r.add_argument("--data", type=Path, default=Path("data/sample"))
    r.add_argument("--out", type=Path, default=Path("out"))
    r.add_argument("--workers", type=int, default=1)
    r.add_argument("--exact", action="store_true", help="50-digit Decimal discounting for yield/curve quotes")

    g = sub.add_parser("generate", help="generate a seeded synthetic data set")
    g.add_argument("--out", type=Path, required=True)
    g.add_argument("--bonds", type=int, default=200)
    g.add_argument("--quotes-per-bond", type=int, default=3)
    g.add_argument("--seed", type=int, default=42)

    b = sub.add_parser("bench", help="latency / throughput / parity benchmarks")
    b.add_argument("--quick", action="store_true")
    b.add_argument("--out", type=Path, default=None)

    d = sub.add_parser("demo", help="end-to-end: sample run + out-of-sample stress run + benchmarks")
    d.add_argument("--out", type=Path, default=Path("out"))
    d.add_argument("--seed", type=int, default=int(time.time()) % 100000)

    a = ap.parse_args(argv)
    if a.cmd == "run":
        _print(run_pipeline(a.data, a.out, EngineConfig(workers=a.workers, exact=a.exact)))
    elif a.cmd == "generate":
        _print(generate(a.out, a.bonds, a.quotes_per_bond, a.seed))
    elif a.cmd == "bench":
        res = run_all(quick=a.quick)
        if a.out:
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(json.dumps(res, indent=2))
        _print(res)
    elif a.cmd == "demo":
        workers = min(4, os.cpu_count() or 1)
        print("== 1/3 sample data set (data/sample) ==", flush=True)
        _print(run_pipeline(Path("data/sample"), a.out / "sample", EngineConfig(workers=1)))
        print(f"== 2/3 out-of-sample stress set (seed={a.seed}, 5000 bonds x 4 quotes) ==", flush=True)
        stress = a.out / "stress_data"
        generate(stress, 5000, 4, a.seed)
        _print(run_pipeline(stress, a.out / "stress", EngineConfig(workers=workers)))
        print("== 3/3 benchmarks ==", flush=True)
        res = run_all(quick=True)
        (a.out / "bench.json").write_text(json.dumps(res, indent=2))
        _print(res)
        print(f"Results written to {a.out}/", flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
