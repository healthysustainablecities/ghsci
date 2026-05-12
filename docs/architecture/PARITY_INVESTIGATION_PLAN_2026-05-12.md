# Las Palmas v2 ↔ Legacy v0 Parity — Investigation & Remediation Plan

**Date:** 2026-05-12
**Baseline parity report:** `reports/las_palmas/v2_vs_legacy_parity_2026-05-12.md`

This plan is the operational follow-up to the parity report. Three gaps were
identified; this document specifies *exactly* how to characterise each one
quantitatively and which fixes to evaluate.

## Scope
- Read-only diagnostics first (no code changes).
- Escalate to controlled experiments only where read-only investigation
  cannot fully explain the magnitude.
- One section per parity gap, plus a separate section for the GTFS pipeline.

---

## Gap 1 — Family 2 density indicators (−70% to −80%)

**Symptom (from baseline report):**

| Indicator | Legacy mean | v2 mean | Δ |
|---|---:|---:|---:|
| `local_nh_population_density` | 7,985 | 2,361 | **−70%** |
| `local_nh_intersection_density` | 162.84 | 33.05 | **−80%** |
| `pop_nh_pop_density` | 10,307 | 3,464 | **−66%** |
| `pop_nh_intersection_density` | 184.86 | 46.96 | **−75%** |

**Working hypothesis:** the NetworkLoader edge-repair commit (`cc2200c`)
straight-lined 71% of edges. The post-repair routable network is much
sparser than legacy's, so any indicator that counts nodes within a 1 km
network buffer comes back proportionally smaller.

### Step 1.1 — Quantify network divergence (read-only)

Compare v2's repaired graph against legacy's by reading both pickles and
producing a one-page diff doc. Inputs:

- v2 graph: `reports/las_palmas/_artifacts/<project_uuid>/network/<sha>/network.pickle`
- Legacy graph: `ghsci-example/example_ES_Las_Palmas_2023/__Las Palmas de Gran Canaria__example_ES_Las_Palmas_2023_pedestrian_network.gpkg` (if present; otherwise re-derive from PBF via the legacy script for one apples-to-apples snapshot).

Metrics to capture for **each** graph:

1. **Node count** (total)
2. **Edge count** (total, directed)
3. **Total edge length** (sum of `data["length"]`, km)
4. **Per-edge length distribution** — histogram bins
   `<25m, 25–50, 50–100, 100–500, 500–1000, ≥1000m`
5. **Degree distribution** — fraction of nodes with degree 1, 2, 3, 4+
6. **Intersection count** — nodes with degree ≥ 3
7. **Per-highway-tag edge count + length** if both graphs preserve the
   `highway` tag (legacy via osmium, v2 via pyrosm: may differ)

**Plan to verify the hypothesis:** if v2's intersection count (degree≥3
nodes) is roughly 1/3 of legacy's, that's a direct quantitative match
to the −70% density miss, and edge repair is confirmed as the cause.

### Step 1.2 — Edge-repair attribution (read-only)

Without re-running anything: from v2's network pickle, characterise the
repair impact directly.

1. Count edges where `geom.length == endpoint_euclidean_distance` (the
   straight-line replacements).
2. Count edges where `geom.length > 1.0 × endpoint_distance` (real
   curved streets the heuristic kept).
3. Of the repaired edges, what's the distribution of original
   `endpoint_distance` lengths? Are most repaired stubs < 50 m
   (consistent with consolidate-bug artefacts) or > 500 m (real long
   curved streets the repair erroneously linearised)?

**Plan to localise the over-repair:** if repaired edges have median
endpoint_d > 100 m, the threshold `> 5 × endpoint_d` is too lenient
(letting real curved streets through); but if median endpoint_d
< 50 m AND there are still 12k of them, then post-consolidate the
network has ~12k tiny merged-intersection stubs — which means
`consolidate_intersections(tolerance=12)` is the structural problem,
not just the repair heuristic.

### Step 1.3 — Buffer-coverage spot-check (read-only)

For 10 randomly-sampled grid cells, compute:

| | v2 | Legacy |
|---|---|---|
| Sample points inside cell | from v2 DB | from legacy CSV `urban_sample_point_count` per row |
| Nodes within 1km network buffer (median over the cell's sample points) | walk v2 graph | walk legacy graph |
| Population sum within 1km buffer (median over sample points) | match observation IDs | from per-cell `local_nh_population_density × buffer area` |

This makes the indicator-level miss traceable to specific graph-shape
differences without running the full pipeline.

### Step 1.4 — Decision point

After Steps 1.1–1.3 we'll have direct evidence for ONE of:

**Hypothesis A**: edge-repair is the dominant cause.
→ Escalate to Step 1.5 (controlled experiments).

**Hypothesis B**: edge-repair is incidental; the real gap is in the
upstream pyrosm read or osmnx consolidate.
→ Escalate to Step 1.6 (reader-level investigation).

**Hypothesis C**: both contribute roughly equally.
→ Both Steps 1.5 and 1.6.

### Step 1.5 — Controlled experiments on edge repair (escalation)

Three runs of the full Las Palmas pipeline, each with one knob changed.
Capture `local_nh_population_density.mean` + `local_nh_intersection_density.mean`
for each.

| Experiment | Change in `network.py::_repair_consolidated_edges` | Or in script |
|---|---|---|
| **E1** Skip consolidate | n/a — set `intersection_tolerance_m=None` in NetworkLoaderParams via script | Easiest test |
| **E2** Tighter repair (`> 2×`) | Change threshold from `5.0` to `2.0` in `_repair_consolidated_edges` | Diagnostic only — temp branch |
| **E3** Tighter repair + min-length cap | `geom.length > 2 × endpoint_d AND endpoint_d < 50m` (real long streets are not touched) | Diagnostic only — temp branch |

**Expected reading:**
- E1 should produce the highest density numbers (no consolidate-bug artefacts but also no node merging).
- E2 will land between E1 and current.
- E3 should be closest to legacy if "real curved streets" matter more than "consolidated stubs".

The legacy `_03_create_network_resources.py` uses
`consolidate_intersections(tolerance=12, rebuild_graph=False)`. The
`rebuild_graph=False` option is the key — it keeps the original geometries
intact and just merges node identities. v2 uses `rebuild_graph=True`
which is what triggers the multi-segment-detour synthesis.

**Plan to find the fix:** if E1 matches legacy magnitude, the fix is
"add `rebuild_graph=False`" as a v2 option and use it for legacy-parity
runs. If E3 matches, the fix is the refined repair heuristic.

### Step 1.6 — Reader-level escalation (only if Step 1.4 → B)

The legacy pipeline uses **osmium** to read the PBF, v2 uses **pyrosm**.
The `network.py` recipe table in v2 already documents a ~10% node/edge
divergence between readers. Specific things to compare on the same PBF:

1. Count of `highway=path` edges that legacy keeps vs v2 keeps
   (pyrosm's `network_type="walking"` filter may include nodes osmium
   discards).
2. Whether either reader keeps OSM ID stability across runs (needed
   for legacy-parity at feature level).

This step **does not propose a fix** — it documents the reader
divergence as out-of-scope for current parity. Switching to osmium
would be a milestone of its own (see `network.py` docstring §
"Reader alternatives evaluated").

---

## Gap 2 — Public open space scores (+22% to +37%)

**Symptom:**

| Indicator | Legacy mean | v2 mean | Δ |
|---|---:|---:|---:|
| `pct_access_500m_public_open_space_any_score__legacy` (%) | 55.36 | 67.48 | +21.9% |
| `sp_access_public_open_space_any_score__legacy` mean × 100 | n/a | 75.6 | +37% vs legacy grid |

### Step 2.1 — Polygon-source diff (read-only)

Inputs:
- v2 OpenSpaceLoader writes features from PBF via the pyrosm + custom
  filters path. Inspect `src/ghsci/loaders/builtins/open_space.py` for
  the tag predicate used.
- Legacy `_06_open_space_areas_setup.py` (find in `ghsci-example/global-indicators/process/subprocesses/`).

Compare:

| Metric | v2 | Legacy |
|---|---|---|
| Total open-space polygon count | from v2 DB `curated.feature` where `type_slug='open_space'` | from `__Las Palmas…1600m_buffer.gpkg` open_space layer |
| Total open-space area (km²) | sum polygon areas | sum legacy areas |
| Polygon size distribution | histogram | histogram |
| Per-OSM-tag breakdown (`leisure=park` vs `leisure=garden` vs `landuse=recreation_ground` …) | v2 must preserve this attribute | similar |

### Step 2.2 — Loader filter audit (read-only)

Read both `open_space.py` (v2) and `_06_open_space_areas_setup.py`
(legacy). Capture differences in:

1. The OSM tag predicate (which tags qualify a polygon).
2. The minimum-area filter, if any.
3. The "private/public" distinction (legacy used a heuristic on tag
   combinations).
4. How polygons are clustered into "open space units" (legacy clusters
   adjacent polygons into a single unit before distance computation;
   v2 may or may not).

### Step 2.3 — Decision point

If Steps 2.1 + 2.2 surface a concrete configuration difference (a
missing filter, a wrong cluster-merge rule), the fix is a one-line
parameter change. If the difference is structural (legacy emits open
space *units* but v2 emits individual polygons), then it's a future
loader-level refactor outside this plan.

---

## Gap 3 — `pt_any` chain (0 rows in v2)

**Symptom:** `pct_access_500m_pt_any_score` (modern + legacy) and the
upstream `sp_access_pt_any_score` returned 0 rows in run 16 because
GTFS was not configured.

### Step 3.1 — Wire GTFS (already shipped in this commit)

Las Palmas's Guaguas feed has been added to
`scripts/run_las_palmas_apply.py`:

```python
gtfs=[
    SourceSelection(
        loader="gtfs_loader",
        params={
            "source_path": str(inputs["gtfs_zip"]),
            "representative_date": "20230503",      # mid-window weekday
            "threshold_class": "frequent_30",       # Boeing & Higgs 2022 parity
            "legacy_no_direction_split": True,      # bit-exact paper parity
        },
    ),
]
```

The first run with GTFS is **run 17**; results in `/tmp/las_palmas_run17.log`.

### Step 3.2 — Verify GTFS-aware indicators populate

After run 17 completes, the previously-empty indicators should produce
rows. Expected non-zero in v2:

- `sp_access_pt_gtfs_any_score` (modern + legacy)
- `sp_access_pt_gtfs_freq_20_score` (modern + legacy)
- `sp_access_pt_gtfs_freq_30_score` (modern + legacy)
- `sp_access_pt_any_score` (max of OSM + GTFS) — should now produce 41,491 rows
- `pct_access_500m_pt_any_score` (modern + legacy)
- `pop_pct_access_500m_pt_any_score` (modern + legacy)

### Step 3.3 — Parity check on PT-frequency indicators

Compare run-17 values to legacy:

| Indicator | Legacy mean | v2 mean (run 17) | Δ |
|---|---:|---|---|
| `pop_pct_access_500m_pt_any_score` | 92.70 % | tbd | tbd |
| `pop_pct_access_500m_pt_gtfs_any_score` | 85.30 % | tbd | tbd |
| `pop_pct_access_500m_pt_gtfs_freq_30_score` | 81.44 % | tbd | tbd |
| `pop_pct_access_500m_pt_gtfs_freq_20_score` | 74.60 % | tbd | tbd |

These are the four highest-confidence parity checks for the GTFS chain —
all four come from the same upstream `pt_stop` feature set, so a single
config mismatch would shift all four together.

### Step 3.4 — If GTFS parity is also poor

Fall-through diagnostics on the Guaguas feed (`gtfs-kit`-shaped):

1. **Representative date validity** — does the feed run service on
   `20230503`? `gtfs_kit.feed.compute_stop_stats(...)` should produce
   non-NaN headways for ~all stops.
2. **Time-window choice** — legacy used 07:00-10:00 AM peak; v2 default
   matches (`weekday_am_peak` = same window).
3. **Direction-split** — `legacy_no_direction_split=True` is already
   set to match the paper.

These are knobs in `GtfsLoaderParams`; tweaking them is config-only,
no code changes.

---

## Deliverables (what to produce when this plan is executed)

1. **`reports/las_palmas/network_parity_2026-05-XX.md`** — Steps 1.1–1.3
   results, decision (A/B/C), and the recommended fix.
2. **`reports/las_palmas/open_space_parity_2026-05-XX.md`** — Steps
   2.1–2.3 results.
3. **`reports/las_palmas/v2_vs_legacy_parity_2026-05-XX.md` (v2)** —
   updated baseline parity report with run-17 GTFS numbers + outcomes
   of Steps 1 and 2.

## Out of scope for this plan

- Switching the PBF reader from pyrosm to osmium (Step 1.6 outcome may
  recommend this as a separate milestone).
- Multi-feed GTFS (Las Palmas has a single Guaguas feed; multi-operator
  cities are validated separately).
- Indicators beyond Family 1–5 (the catalog has 45 v1 slugs; all 45 are
  exercised by run 16/17).
- Cross-city validation; this plan is Las Palmas only.

## Order of operations

Independent — each step in §1, §2, §3 can run in parallel.
But §3 is **shipped first** (this commit) because it's a one-config
change that unblocks 8 currently-empty indicators.

Recommended workflow:

1. **Run 17** completes (shipped now) → captures GTFS baseline.
2. Steps 1.1, 1.2 → network-divergence diff doc.
3. Step 1.3 → buffer-coverage spot-check.
4. Step 1.4 → decision A/B/C.
5. Step 1.5 OR 1.6 (or both) → fix recommendation.
6. In parallel: Steps 2.1, 2.2, 2.3 → open-space loader audit.
7. Update parity report with all measurements.
