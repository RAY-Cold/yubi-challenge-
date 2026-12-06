# yubi-challenge – High-Precision Bond Pricing Engine (Problem 1)

A deterministic, high-throughput bond pricing engine. It takes term sheets, market quotes, a zero curve and primary-issuance order books, and returns prices, yields (including yield-to-worst for callable bonds), risk measures, key-rate durations, Z-spreads, settlement amounts and the price elasticity of investor demand.

## Run it (one command)

```bash
make run
```

This command:
1. Builds the Docker image. The base image is pinned by digest and the test toolchain is fully pinned. The full test suite runs as a **build gate**: if any invariant fails, no image is built.
2. Runs the end-to-end demo:
   - prices the sample data set in `data/sample`
   - generates and prices a fresh **out-of-sample** stress set (5,000 bonds × 4 quotes, new random seed every run)
   - runs the latency, throughput and numerical-parity benchmarks

On a 2-vCPU machine a clean build plus the run takes about 30 s.

Without Docker (Python ≥ 3.11, no third-party runtime dependencies):

```bash
make local                                    # same demo
PYTHONPATH=src python -m bondpricer run --data data/sample --out out [--workers 4] [--exact]
PYTHONPATH=src python -m bondpricer generate --out my_data --bonds 1000 --seed 7
PYTHONPATH=src python -m bondpricer bench
pip install -r requirements-dev.lock && make test           # unit + edge + invariant tests, coverage
make test-thorough                                          # 5,000 random examples per invariant
```

## Architectural execution flow

```
term_sheets.json ─► Bond.from_dict ─► validate ─► generate_schedule ─► exact cash flows (Fraction)
                                         │             (stubs, EOM, BDC, holidays)
quotes.csv ─► settlement date (T+n, calendar) ─► build_context(bond, settle)
                                         │   remaining flows, exact t_k (coupon periods), exact accrued
                                         ▼
            yield quote ──► dirty_price(y)          ┐
            price quote ──► yield_from_dirty(P)     ├─► analytics: clean/dirty/accrued, YTM,
            curve quote ──► price_from_curve(z)     ┘   Macaulay/modified duration, convexity, DV01
call_schedule ─► yield-to-call per call date ─► yield-to-worst + worst date
curve.json ─► ZeroCurve ─► curve price, Z-spread, analytic key-rate durations
order_books.json ─► demand Q(y) ─► Q(P) ─► clearing yield, subscription, arc + fitted elasticity
                                         ▼
   out/results.csv · curve_risk.csv · order_book_analysis.json · summary.json (SHA-256 of results)
```

| Module | Responsibility |
|---|---|
| `dates.py` | month arithmetic with clamping and the EOM rule |
| `daycount.py` | 7 day-count conventions, exact `Fraction` results; ACT/ACT ICMA stub handling |
| `calendars.py` | business-day conventions, holiday calendars, T+n settlement |
| `schedule.py` | backward/forward generation, short/long first/last stubs, pinned first coupon |
| `bond.py` | term-sheet validation, exact coupon/principal flows, amortization, ex-coupon, accrued |
| `pricing.py` | price ↔ yield (safeguarded Newton), duration, convexity, DV01, yield-to-call / worst |
| `reference.py` | independent 50-digit Decimal pricer and half-even output rounding |
| `curve.py` | zero curve (log-linear DF / linear zero), curve pricing, Z-spread, key-rate durations |
| `elasticity.py` | order-book demand curve, clearing yield, price elasticity of demand |
| `engine.py` | batch engine: fault isolation, process pool, deterministic output digest |
| `generator.py` / `bench.py` / `cli.py` | synthetic data, benchmarks, CLI |

## Input formats

**Term sheet** (`term_sheets.json`, list). Rates are decimals (7.25% = `0.0725`).
```json
{"bond_id": "GSEC-2034", "issue_date": "2024-10-07", "maturity_date": "2034-10-07",
 "coupon_rate": 0.0679, "frequency": 2, "day_count": "30/360", "calendar": "IN",
 "business_day_convention": "FOLLOWING", "stub": "SHORT_FIRST", "eom": false,
 "first_coupon_date": null, "settlement_days": 1, "ex_coupon_days": 0, "redemption_pct": 100,
 "amortization": [{"date": "2028-10-07", "percent": 25}], "holidays": ["2026-03-04"],
 "call_schedule": [{"date": "2029-10-07", "price": 101}, {"date": "2031-10-07", "price": 100}]}
```
- `frequency`: 1, 2, 4 or 12; `0` means zero coupon (with optional `yield_compounding`).
- `day_count`: `ACT/360`, `ACT/365F`, `ACT/ACT ISDA`, `ACT/ACT ICMA`, `30/360`, `30E/360`, `30E/360 ISDA`.
- `call_schedule`: optional issuer calls on coupon dates, with the price paid per 100.

**Quotes** (`quotes.csv`): `quote_id, bond_id, trade_date, quote_type, value, face_amount`.
- `quote_type` is `clean_price` (per 100), `yield` (decimal) or `curve` (value = Z-spread in bp).
- An optional `settlement_date` column overrides T+n.

**Curve** (`curve.json`): continuously compounded zero rates by ACT/365F tenor.

**Order books** (`order_books.json`): `issue_size` plus bids `{investor, amount, min_yield}`.

## Conventions (stated explicitly)

- **Yield:** street/ICMA yield. Time is measured in coupon periods: 30/360-family bonds use 30/360 time, actual-day bonds use ICMA period counting. Discounting runs to the unadjusted coupon date.
- **Coupon entitlement:** decided by the *unadjusted* coupon date.
- **Ex-coupon window:** gives negative accrued, and the next coupon goes to the seller.
- **Settlement amount:** = (clean rounded to 6 dp + **exact** accrued) × face / 100, rounded half-even to 2 dp.
- **Callable bonds:** quotes are priced to maturity; `yield_to_worst` / `worst_date` report the lowest yield over maturity and every remaining call.
- **Key-rate durations** (`curve_risk.csv`): the % price change for a 1 bp move of each curve pillar. They are computed analytically, and the buckets sum to the parallel duration.
- **Calendar `IN`:** illustrative, with only the fixed-date national holidays. Lunar-calendar holidays must be supplied via `holidays`.

## Repository layout

```
├── README.md          this file
├── SUBMISSION.md      technical write-up
├── Dockerfile         pinned image; tests run as a build gate
├── Makefile           run / test / bench targets
├── pyproject.toml     package metadata (runtime deps: none)
├── requirements-dev.lock
├── src/bondpricer/    engine source
├── tests/             golden, edge-case, property/invariant, engine and CLI tests
└── data/sample/       sample inputs (seeded generator output + hand-written edge cases)
```
