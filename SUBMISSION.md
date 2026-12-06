# Problem 1 – High-Precision Bond Pricing Engine

**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine
**Candidate Name:** Rahul Anand Y
**Institution & Roll Identifier:** Vellore Institute of Technology, Chennai | 23BCE1650
**GitHub Repository Link:** `https://github.com/RAY-Cold/yubi-challenge-`
**Target Commit Hash:** `75430ebb23aad9628d2f8ea56262c53ca9086bf4`

## 1. Problem Definition
Price bonds from term sheets and market data, exact to the date and paisa, identically everywhere. "Price elasticity of demand" is read as book-building: how investor demand responds to the offer price.

## 2. Solution Approach (user view)
1. Put `term_sheets.json`, `quotes.csv` (clean price, yield, or curve + spread), `curve.json` and `order_books.json` in a folder.
2. `make run` validates, builds schedules, prices each quote and analyses each order book.
3. `results.csv`: prices, accrued, YTM, yield-to-worst, durations, convexity, DV01, Z-spread, settlement amount. `curve_risk.csv`: key-rate durations. Plus a SHA-256 digest.
4. A bad row produces an `ERROR` row; the batch never aborts.

**Trade-offs:** exact rationals for money, float64 for discounting (parity tested); entitlement on unadjusted coupon dates; street (ICMA) yields.

## 3. User Interface
CLI (`run | generate | bench | demo`) with file I/O, built for batch pipelines.

## 4. System Architecture & Technical Approach
`daycount → schedule → bond → pricing → curve / elasticity → engine`

- **Day counts:** seven conventions, all returning `Fraction`. ICMA stubs are tiled with notional periods from the maturity-anchored grid.
- **Schedule:** stubs, pinned first coupon, EOM rule, five business-day conventions, holidays. Dates are `anchor ± k·step` (memoised), so they never drift.
- **Pricing:** `P(y)=Σ CFₖ(1+y/f)^(−tₖ)`, with exact `tₖ`. P, P′ and P″ come from one pass; the yield comes from bracketed Newton with bisection fallback (unique root). Also covers ex-coupon, amortization, redemption premium, zero coupons and negative yields.
- **Callable bonds:** yield-to-call on truncated flows; yield-to-worst = minimum, non-worst calls pruned before solving.
- **Curve:** log-linear DF zero curve, Z-spread, and *analytic* key-rate durations (one pass, using ∂lnDF/∂rᵢ).
- **Elasticity:** demand Q(y) is mapped to Q(P). Outputs: cut-off yield, subscription ratio, arc elasticity, and an OLS fit of ln Q on ln P.
- **Engine:** process pool, ordered merge, standard library only.

## 5. Invariants, Concurrency & Edge Conditions
- Price↔yield round trip below 1e-9; P strictly decreasing and convex.
- Dirty = clean + accrued; accrued within coupon bounds.
- Schedule contiguous; principal conserved; a regular ICMA period is exactly 1/f.
- Float within 1e-12 (relative) of a 50-digit Decimal reference.
- YTW ≤ YTM; the chosen call reprices exactly.
- ΣKRD equals the parallel duration; analytic KRD matches bump-and-reprice.
- Output bit-identical across worker counts; pull-to-par across coupons.

These are Hypothesis property tests over random term sheets (derandomized build gate; 5000 examples in `make test-thorough`), plus golden ISDA/ICMA values and edge cases (leap-day EOM, stubs, ex-coupon, holidays, imminent calls, invalid data). Coverage: 93%.

## 6. Empirical Benchmarks
Docker `python:3.12.8-slim`, 2 vCPU x86-64, fresh-seed synthetic data.

| Metric | p50 | p99 |
|---|---|---|
| price from yield | 1.7 µs | 15 µs |
| yield from price | 9.4 µs | 104 µs |
| context build (warm bond) | 23 µs | 217 µs |
| first quote of a bond (schedule setup) | 64 µs | 1.28 ms |

- Full quote (prices, YTW, Z-spread, KRDs): ≈3,500 quotes/s (1 worker), 5,000 (2). 20,014 out-of-sample quotes: 3.9 s.
- Max float error 1.2e-12 per 100 face.
- The sample digest is identical on Python 3.12 and 3.13.
- Clean build, tests and demo together take 26 s.

## 7. Trade-Off Analysis & Scalability Limits
Exact rationals cost CPU but make cash exact; Python is auditable, a compiled core ≈50× faster. Bump-and-reprice KRD halved throughput; the analytic pass recovered it.

**At 10× scale:**
1. `Fraction` arithmetic in context build. Fix: cache contexts per (bond, settle date), since most trades share T+1.
2. Single-node CPU. Fix: shard by `bond_id` with the same deterministic merge.
3. CSV I/O. Fix: Arrow streaming. The yield solve also vectorises with NumPy.

## 8. AI Assistance Audit Log
- **Tool:** Claude Opus 5.5 (Anthropic, claude.ai) generated the code, tests and docs. `I reviewed the generated code module by module, ran the test-suite and the full Docker pipeline on my laptop, and hand-checked accrued interest and price for the sample G-sec (EDGE-GSEC) against the formulae.`
- **ICMA anchor bug.** Notional periods were built from each period's own end. For an EOM-flagged bond maturing on the 29th, the clamped 28-Feb was treated as a month end, so a regular period measured 33/31 instead of 1. The Hypothesis invariant caught it. Fix: tile from the maturity/issue grid.
- **Arbitrary yield floor.** A −0.99f bracket overflowed `exp` on 30-year monthly bonds and missed real yield-to-call roots for imminent calls. Fix: floor at −f(1−10⁻⁹) with a saturating exponent.
- **Inverted pruning.** The AI's YTW shortcut skipped exactly the calls that *are* the worst (wrong inequality direction). The test "premium bond → worst is first call" failed; the inequality was fixed.
