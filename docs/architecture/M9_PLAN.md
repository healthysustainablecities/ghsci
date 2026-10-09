# M9 — GTFS Public-Transport Ingestion

**Goal.** Ship `GtfsLoader`: per-stop headway derivation from operator-
supplied GTFS feeds. Drives the WHO Healthy Cities indicator
*"share of population within 400m walking of a public transport stop
with headway ≤ 20 min during weekday morning peak"*.

**Scope deliberately narrow** (per slice-9-research validation): one
slice, no Layer 2 YAML cascade, no v2/legacy dual-YAML — the
configuration surface for GTFS is small enough that operator
overrides land in `GtfsLoaderParams` directly. Reproducing the
GHSCI v0 paper's behaviour is two parameter values, not a separate file.

## Single slice

Replaces ~600 LOC of legacy `_gtfs_utils.py` + `_10_gtfs_analysis.py`
(urbanaccess-based, hand-rolled headway math) with a thin Pydantic
loader on top of `gtfs-kit`'s `compute_stop_stats`.

**Files to add:**
- `src/ghsci/loaders/builtins/gtfs.py` — the loader (~150 LOC).
- `src/ghsci/loaders/taxonomies/gtfs_vocab.py` — TCQSM time-window enum,
  NACTO frequency-class thresholds, GTFS-spec `route_type` enum,
  pinned as Pydantic `Literal` types.
- `tests/unit/test_gtfs_loader.py`.
- `tests/contract/test_gtfs_loader_contract.py` (parameterized over
  `[memory, duckdb]`).

**Files to modify:**
- `pyproject.toml` — add `gtfs-kit>=12.0.0`. Drop `urbanaccess` if it
  was ever vendored (it isn't currently; legacy v0 used it but the v2
  tree has no transit dep until M9).

## Design (post-research-validation refinements)

Per the slice-9 industry-research pass:

1. **Library: `gtfs-kit`** — actively maintained (MIT, MRCagney NZ
   transport consultancy), pandas-native, built-in
   `compute_stop_stats(dates, headway_start_time, headway_end_time)`
   returns per-stop `mean_headway`, `min_headway`, `max_headway`,
   `num_trips`. Replaces the legacy 240-LOC custom join.

2. **Output: per-stop point features** (PoiLoader pattern). One
   `pt_stop` feature per GTFS `stops.txt` row, with
   `attributes_json = {headway_min, route_types, agency_ids,
    feed_id, interpolated, time_window, threshold_class, ...}`.
   Indicators query
   `feature_type='pt_stop' AND attributes_json.headway_min <= 20`
   via `ST_DWithin(population_grid, pt_stop, 400m)`.

3. **Layer 1 vocabularies** (taxonomies/gtfs_vocab.py) pinned to
   external standards:
   - `TCQSMTimeWindow` (TCRP Report 165, Transit Capacity & QoS
     Manual 3rd ed.): `weekday_am_peak`, `weekday_midday`,
     `weekday_pm_peak`, `weekday_evening`, `weekday_night`,
     `saturday_daytime`, `sunday_daytime`.
   - `NACTOFrequencyClass` (NACTO Transit Street Design Guide
     "Service Frequency" chapter): `frequent_10` (≤10 min, "very
     frequent"), `frequent_15` (≤15 min, NACTO "frequent"),
     `frequent_20` (≤20 min, default), `frequent_30` (≤30 min,
     the GHSCI v0 paper's threshold).
   - `RouteType` (GTFS spec values 0/1/2/3/4/5/6/7/11/12).

4. **Configuration via `GtfsLoaderParams`** — no Layer 2 YAML overlay.
   The full operator surface:
   ```python
   class GtfsLoaderParams(BaseModel):
       feature_type_id: str
       region_record_ref: str = "project_region"
       feed_paths: list[str]                       # one or more .zip paths
       time_window: TCQSMTimeWindow = "weekday_am_peak"
       threshold_class: NACTOFrequencyClass = "frequent_20"
       route_types: list[RouteType] | None = None  # None = no filter
       agency_ids: list[str] | None = None         # None = all
       interpolate_stop_times: bool = False
       representative_date: str                    # YYYY-MM-DD; required
       legacy_no_direction_split: bool = False     # pool the directions (NOT legacy parity)
   ```

5. **Multi-feed**: each feed loaded independently via
   `gtfs_kit.read_feed`; resulting per-stop frames stitched via
   `pd.concat` with `stop_id` namespaced as `{feed_id}:{stop_id}`
   (Conveyal R5 / OpenTripPlanner convention). No spatial-proximity
   matching in the loader — that's an indicator-layer concern (the
   400m buffer naturally unions nearby stops).

6. **Per-direction split + min-across-directions** is the v2 default
   (Conveyal R5 convention). Legacy GHSCI splits by direction and keeps
   the lowest too; `legacy_no_direction_split=True` pools the directions
   and is NOT parity (corrected 2026-10: this plan first said it was).

7. **Stop-times interpolation** is opt-in via
   `interpolate_stop_times=True`; we delegate to gtfs-kit's native
   interpolation (`Feed.fill_stop_times` or equivalent). Legacy v0's
   own interpolation had a bug (interpolated when only one of
   arrival/departure was null; GTFS spec defines them as fallbacks for
   each other). gtfs-kit gets it right.

## What gets DEFERRED (honest scope)

- Per-direction split is **conditional on gtfs-kit native support**.
  If `compute_stop_stats` accepts a per-direction grouping key, ship
  it in this slice. If not, ship without it and add as a follow-up
  commit (~20 LOC) with its own codex review pass. **Decision at
  implementation time, not now.**
- GTFS-Realtime ingestion (live-feed corrections) is M9.x scope,
  not v1.
- Frequency-table-aware override (`frequencies.txt`): gtfs-kit does NOT
  handle it (corrected 2026-10). The default model ignores the file; the
  legacy headway model (`headway_model: legacy`) reads it.

## Acceptance

- **Tier 2 unit**: params validation; loader raises clear errors on
  missing feed_paths / bad date / unrecognized route_type; multi-feed
  namespacing.
- **Tier 3 contract**: synthesize a tiny GTFS feed in-memory, feed it
  through GtfsLoader, assert per-stop features land in
  `curated.feature` on both backends with correct
  `attributes_json.headway_min` values.
- **Tier 4 integration**: real Las Palmas example feed (legacy v0 has
  it: `process/data/transit_feeds/Example/...`) — slice 9 ports it
  inline as a frozen test fixture; assert headway values within
  ±0.5 min of the legacy v0 paper's numbers (the legacy counter,
  `headway_model: legacy`, reproduces legacy's table exactly).

## Verification

```bash
make test-fast           # unit + contract + decorator (~60s)
make lint                # ruff
mypy --strict src/ghsci  # types
```

Plus the per-milestone codex adversarial review loop that's been
running on M8 (slices 3/4/5 each converged in 2-4 fix rounds).

## Out of scope

- GTFS Realtime (live trip updates).
- Frequency table-only feeds (rare; gtfs-kit handles them natively
  but we don't optimize for them).
- Auto-fetching feeds from transitfeeds.com or MobilityData. Legacy
  is operator-supplied and v2 keeps that posture (reproducibility
  + the same airgapped-deploy posture as M8 OsmLoader Mode A).
