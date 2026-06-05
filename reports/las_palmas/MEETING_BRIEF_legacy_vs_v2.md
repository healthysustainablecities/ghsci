# Meeting brief — Legacy (v0) vs Modern (v2) indicator divergence

_Las Palmas reference. Prepared 2026-05-27._

## The one-sentence framing

> Our indicator **kernels are proven 1:1 with legacy** (all formula-parity tests pass exactly).
> The differences fall into **two buckets**: (A) divergences we *chose* on purpose, and
> (B) divergences caused by **upstream loader data**, not the indicator math.

Keep these two buckets separate all meeting — they have different owners and different fixes.

---

## Bucket A — Intentional formula differences (the `__legacy` slugs)

We deliberately ship two versions where the math is meaningfully different. "Different formula → different slug."
These are **not bugs** — the decision is whether to keep both, default to one, etc.

| Family | Legacy formula | Modern formula | Talking point |
|---|---|---|---|
| **F1 access scores** | binary hard cutoff: `1 if d ≤ 500m else 0` | soft logistic, continuous [0,1] | **Legacy = what the published 25-city study actually used.** The soft scorer existed in v0 but was never wired in. |
| **F3.2 daily living** | sum of 3 binary scores (int 0–3) | weighted mean of 4 (adds open space), [0,1] | Modern adds public open space + is continuous. |
| **F3.3 walkability** | z-score vs *the city's own* mean/sd | z-score vs bundled 25-city benchmark | Modern can be systematically negative for below-benchmark cities (Las Palmas ≈ −2.22). This is correct, not a bug. |
| **F4 grid roll-ups** | `pct_access_*` ×100 → percent 0–100 | stays [0,1] | Pure scaling + binary-vs-soft upstream. |
| **F2 / F5** | *no legacy variant* | same kernel | Math is identical to legacy. |

**Decision to raise:** which formula is the default/headline number going forward? Do we keep publishing both?

---

## Bucket B — Unintended end-to-end gaps (upstream loader data)

Same math, different inputs. **This is where the real work is.** Three tiers:

### ✅ Parity-grade (no action needed)
- `population_per_sqkm`: **+1.4%**
- `pop_pct_access_500m_fresh_food_market_score` (legacy %): 53.91 → 52.58 (**−2.5%**)
- `pop_pct_access_500m_pt_any_score`: 92.70 → 92.59 (**−0.12%**)

### ⚠️ MAJOR gap — densities, v2 ≈ 30% of legacy
- `pop_nh_pop_density`: 10,307 → 3,464 (**−66%**)
- `pop_nh_intersection_density`: 184.86 → 46.96 (**−75%**)
- `local_nh_population_density`: 7,985 → 2,361 (−70%)
- `local_nh_intersection_density`: 162.84 → 33.05 (−80%)

**Root cause:** NetworkLoader edge-repair (commit cc2200c) straight-lines ~71% of edges → sparser
network → fewer nodes reachable in the 1 km buffer. The roll-up math is mechanically correct.
**This is the #1 thing to fix.**

### ⚠️ Outlier
- `pct_access_500m_public_open_space_any_score__legacy`: 55.36 → 67.48 (**+22%**) → OpenSpaceLoader polygon parsing.

### Population totals
v2 vs legacy region: +6.44%; centroid-inclusion recipe matches per-cell within <1% (96.3% cells exact).

---

## What I want to decide today

1. **Densities (Bucket B):** agree this is the priority. Do we revisit the NetworkLoader edge-repair,
   or is the sparser network actually *more* correct and legacy was inflated? → need a call on which is "truth."
2. **Open-space outlier:** who takes the OpenSpaceLoader polygon-parsing dig?
3. **Bucket A formulas:** which is the default we publish — legacy-faithful or modern? Keep both?
4. **Definition of "parity":** is ≤3% our acceptance bar? Densities clearly fail it; access scores clearly pass.

## Sources
- `reports/las_palmas/v2_vs_legacy_parity_2026-05-12.md` (main comparison)
- `reports/las_palmas/v2_vs_legacy_parity_2026-05-12_ADDENDUM_GTFS.md` (transit)
- `docs/architecture/PARITY_INVESTIGATION_PLAN_2026-05-12.md` (playbook)
- `tests/parity/test_las_palmas_indicators_parity.py` (formula 1:1 proof)
