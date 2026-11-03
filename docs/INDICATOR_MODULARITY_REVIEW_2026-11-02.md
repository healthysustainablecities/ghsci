# Indicator modularity and grouping review (2026-11-02)

**Question.** Are indicators that share a methodology built from shared code, with only the
step that differs declared per indicator? Example: access to a pharmacy and access to a
restaurant should differ only in which destinations they route to. And are indicators
grouped by meaning, consistently?

**Code reviewed.** PR #859 (`feat/legacy-core-destination-walkability`, commit `78170850`):
- `src/ghsci/indicators/builtins/` (17 modules, 8,630 lines, 111 indicators);
- the grouping metadata on every spec;
- the frontend views that group indicators.

> **Status (2026-11-02): implemented.** R1–R6 landed in the branch
> `refactor/indicator-families`, stacked on PR #859. R2 is the key rename (one key per
> destination), R3 is the `Topic` vocabulary, and R6 is `city_profile.py`.
> The review below describes the code **before** that change. For the current
> module map see `docs/architecture/11_INDICATOR_CATALOG.md`.

---

## TL;DR

**The computation is modular. The declarations are not. The grouping metadata is
inconsistent.**

- **Computation is shared where it should be.**
  - All accessibility indicators use one routing engine: one graph, one snap and one
    nearest-destination field per destination, shared by every producer and both origin
    supports.
  - Scoring is one function, `score_array`, used at sample point and at grid.
  - All regional rollups come from one generator table.
  - Walkability uses one z-score kernel.
- **A destination is not a first-class concept.** Adding "access to pharmacy" today takes
  a POI taxonomy rule plus **five edits in five Python files**:
  - three hand-typed slug strings;
  - one list that must keep the same *order* as another;
  - two separate pieces of display copy.

  Each destination also goes by up to **three different keys** along its own chain
  (`public_transport_osm` → `pt_osm_any`; `pt_stop_headway_le_20` → `pt_gtfs_freq_20`).
- **Four grouping systems disagree.**
  - `category` mixes themes with one computation kind: 23 rollups (21 regional, 2 grid)
    are filed as `aggregation`, away from their own theme.
  - The portal `topic` is a second, almost identical theme vocabulary.
  - `metric_family` keys mix sample-point slugs with semantic names.
  - Modules are split by pipeline stage, so one theme (accessibility) spans five modules
    and one module (`covariates.py`) spans three themes.
- **Recommendation:** a single destination registry (R1) and a single theme vocabulary (R3).
  - Together they make "access to X" and "count of X" a **one-row change**.
  - They make the run timeline, the picker and the catalog agree.
  - Every number stays the same, verified by the existing legacy oracle and catalog
    snapshots.
  - Three smaller cleanups are optional (R4–R6). §5 names what I would *not* build.

---

## 1. Families and what they share

| Family (methodology) | Indicators | Modules | Shared code | Declared per indicator |
|---|---|---|---|---|
| **Network accessibility**: distance to the nearest destination, then a score at sample point / grid / region | 8 distances, 9 sample-point scores, 9 grid scores, 9 regional shares (pt_any included) | `accessibility.py`, `access_scores.py`, `grid_accessibility.py`, `composites.py` (pt_any), `_rollups.py` | ✅ routing engine (`_prepare_routing`, `nearest_destination_field`, `shared_network_routing`)<br>✅ destination filtering (`_matches_predicate`)<br>✅ scoring (`score_array`)<br>✅ each family generated from a table (`register_from_table`) | ❌ the destination is declared **5 times** (see §3) |
| **Daily living**: sum of three access scores | sample point, grid, region, unweighted region | `composites.py`, `_rollups.py` | ✅ rollups generated | fine: a fixed formula over three named scores |
| **Neighbourhood density**: mean density within a 1 km network reach | 2 producers, 2 grid, 4 regional | `accessibility.py`, `_rollups.py` | ✅ same engine as accessibility; one producer table; rollups generated | fine |
| **Walkability vs the city / vs 25 cities** | `sp_walkability_index`, `all_cities_walkability`, 3 `z_*` terms, 4 flags, regional shares | `composites.py`, `_rollups.py` | ✅ one z-score kernel; the terms and the sum read one table (`_Z_COMPONENTS`) | ⚠️ two flag spec builders that differ only in their reference (§4, R5) |
| **City profile**: area, population, density, intersections, sample points, at grid + region | 14 | `covariates.py`, `population_per_sqkm.py` | ⚠️ partly | ⚠️ grid/region twins split across the two modules; count/area written three ways (R4) |
| **Destination summaries**: counts and densities per POI category | 36 | `destinations.py` | ✅ one table, one generator; densities reuse the city's area and population results | ⚠️ its own destination list, a sixth one (R1) |
| **Rollups**: a finer grain aggregated up | 23 | `_rollups.py` | ✅ one generator, one weighting rule | the access rows repeat the destination as slug strings |

**What already works well, and should stay:**
- the engine/declaration split (`_accessibility_core` holds the algorithm, `_accessibility_config` the destination table);
- `register_from_table`, the generic table-to-indicators helper;
- the rollup generator;
- `score_array` as the single scoring function ("so the two cannot drift");
- the `methodology` policy object, which switches behaviour without new slugs.

---

## 2. Semantic grouping: four systems that disagree

| System | Used by | Values | Problem |
|---|---|---|---|
| `category` | catalog, indicator list API, run timeline and Settings (`families.ts`) | accessibility, aggregation, density, destinations, population, urban_form, walkability | `aggregation` is a computation kind, not a theme. All 23 rollups (21 regional, 2 grid) are filed there, so the city share of access to a convenience store sits in "Aggregations" in the run timeline but under "Access to destinations" in the picker. `population_per_sqkm` is `population` while its theme is density; intersections are `urban_form` while neighbourhood intersection density is `density`. |
| `topic` (publication) | portal picker, Overview, Compare | access, walkability, density, destinations, city_profile | Clean, but a second vocabulary for nearly the same idea: `category` and `topic` almost map 1:1, and nothing keeps them aligned. |
| `metric_family` | links one quantity across grains (picker, bake) | e.g. `sp_access_convenience_score`, `neighbourhood_population_density`, `region_population` | Keys mix sample-point slug names with semantic names. The access families are keyed by a slug that is never published. |
| module | code layout | producers / scores / grid / composites / rollups / covariates | Split by pipeline stage, not by theme. Fine for the engine, but it is why one destination spreads over five files. |

Examples a reader would notice:
- In the run timeline, `pop_daily_living` is in "Aggregations", `sp_daily_living_score` in
  "Accessibility", and the picker shows both under "Access to destinations".
- `local_nh_population_density` is `density`; its regional share
  `pop_pct_nh_population_density_meets_threshold` is `aggregation`; the portal topic of
  that share is `walkability`.

---

## 3. Test case: add "access to pharmacy" (and its counts)

**Today:**

| # | Where | What |
|---|---|---|
| 0 | `loaders/data/who_destinations.yaml` | the POI rule (`amenity=pharmacy`), which is legitimately data |
| 1 | `_accessibility_config.DESTINATION_CATEGORIES` | `_DestSpec(producer_slug="sp_distance_pharmacy_m", …)` |
| 2 | `access_scores._FAMILY_1` | slug, name, the distance slug again as a string, and the portal copy |
| 3 | `grid_accessibility._KEYS` | the key, **at the same position** as row 1 (`zip(_KEYS, DESTINATION_CATEGORIES, strict=True)`): reorder one list and every grid score silently routes to the wrong destination |
| 4 | `_rollups._ACCESS` | the grid slug and the region slug as strings, and a name |
| 5 | `destinations.DESTINATIONS` | the key again, and a second piece of copy |

That is five Python edits in five files, with three hand-typed slug strings and two pieces
of copy for one concept, before any test runs.

**Proposed:** rule 0 plus **one registry row**. Every family is generated from it.

---

## 4. Recommendations

### R1. One destination registry (high value)

A single `Destination` record per destination, in one module, read by every family:

```python
Destination(
    key="convenience",                           # the one key every slug uses
    select=Select("poi", "category", "convenience"),  # which features, as _DestSpec today
    required=True,
    copy=Copy(noun="Convenience stores", access_label="Access to a convenience store", …),
    measures=frozenset({"access", "count"}),     # which families apply
)
```

- **One registry drives every family.** The distance producers, sample-point scores, grid
  scores, regional shares and destination counts all iterate it.
- **The positional coupling goes away:** grid keys come from the record, not from a
  parallel tuple.
- **Combined destinations are declared once.** `pt_any` (the better of OSM and GTFS) becomes
  `Combined(key="pt_any", members=("pt_osm_any", "pt_gtfs_any"))`, generating both its
  sample-point and grid composites. Today they are written separately in two modules.
- **`measures` makes the extension the user asked for explicit.**
  - Restaurants, cafés and the rest can get access indicators by adding `"access"`.
  - Open space and GTFS stops can get counts by adding `"count"`.
  - No new code either way.
- **Copy is authored once per destination** and templated per family, as the destination
  counts already do.
- **Numbers do not change:** same predicates, same engine, same scoring. The catalog
  snapshot and the legacy oracle prove it.

### R2. One key per destination (decision needed)

Each destination currently goes by different keys along its chain. The score, grid and
region slugs are legacy names (parity-locked); the distance slugs are GHSCI's own.

| Destination | Distance slug key | Score / grid / region key |
|---|---|---|
| OSM transit stops | `public_transport_osm` | `pt_osm_any` |
| GTFS stops | `pt_stop` | `pt_gtfs_any` |
| GTFS ≤ 30 min | `pt_stop_headway_le_30` | `pt_gtfs_freq_30` |
| GTFS ≤ 20 min | `pt_stop_headway_le_20` | `pt_gtfs_freq_20` |

- **Option A:** rename the four distance producers to the legacy key, e.g.
  `sp_distance_pt_osm_any_m`. They are sample-point intermediates, not shown in the portal.
  Under the "no backward compatibility" posture this is a clean break, but stored result
  sets and parity tooling that name them must follow.
- **Option B:** keep them and carry a `distance_key` override on the record. No renames,
  but the inconsistency stays visible.

### R3. One theme vocabulary (high value, display only)

- Make `category` the theme and never a computation kind.
  - A rollup inherits its base's category.
  - "How it was formed" already lives in `computation_kind` and the derived basis note.
- Use one vocabulary for both systems (access, walkability, density, destinations,
  city_profile). Either derive the publication `topic` from `category`, or have a test
  assert they agree.
- Settle the in-between cases by quantity:
  - population and intersection density → `density`;
  - area, population and the counts → `city_profile`.
- Re-key `metric_family` by meaning (`access_convenience`, `population_density`).
- **Cost:** `category` is display-only (catalog sync, indicator list, run timeline and
  Settings). The frontend family table and messages change; computation does not. The
  catalog snapshot baselines change by design.

### R4. One "count of points" and one "per km²" generator (optional)

- **Count/area is written three ways:**
  - population density divides inline, at both grains;
  - intersection density divides inline, at both grains;
  - destination density is a composite over the count and `region_area_sqkm`.
- **Counting points in an area is done three ways:**
  - sample points use a database containment count;
  - intersections use computed points and `ST_Contains`;
  - destinations use features and `ST_Intersects`.
- The predicate differences are legacy-faithful and should stay. The structure could still
  be one generator, parameterised by point source and predicate, with "per km²" always a
  composite over the matching area indicator. The grid/region twins split between
  `covariates.py` and `population_per_sqkm.py` would then sit together.
- Medium value: these quantities rarely gain new members. Do it only alongside R3.

### R5. One "compare with the 25-city reference" table (small)

`_threshold_flag_spec` (density ≥ 5,700 / intersections ≥ 100) and `_median_flag_spec`
(walkability above / below the median) are the same shape: flag a grid indicator against a
bundled reference. One table of `(base slug, relationship, reference)` would generate all
four flags and their regional shares.

### R6. Group modules by theme where it costs nothing (small)

Keep the engine modules as they are. Move the city-profile grid/region twins into one
module, and keep the accessibility family's declarations next to the registry, so a reader
finds one place per theme.

---

## 5. What I would not do

These were considered and rejected as over-engineering:
- **No indicator plugin system and no YAML-defined indicators.** Python tables plus
  `register_from_table` are already the right altitude; a DSL would hide the formulas.
- **No class hierarchy of indicator types.** Families differ in their kernels, not in a
  shared interface worth abstracting.
- **No renaming of legacy-locked slugs** (`pct_access_500m_*`, `pop_pct_*`, `sp_access_*`).
  They are parity identifiers in baked tiles, baselines and the portal.
- **No merging of legitimately different predicates.** `ST_Contains` for intersections and
  `ST_Intersects` for destinations follow legacy and stay as parameters, not one blended rule.

---

## 6. Proposed order and risk

| Step | Changes | Numbers change? | Proof |
|---|---|---|---|
| R1 + R5 | builtins tables → one registry; generators read it | no | catalog snapshot identical except intended slug keys; legacy oracle on Las Palmas; `make test-fast` |
| R2 (option A) | 4 distance slugs renamed | no (values), yes (slugs) | same, plus a grep for stale names in docs and tooling |
| R3 | `category`, `topic`, `metric_family` values; frontend families and messages | no | published-metrics fixture diff reviewed by hand; svelte tests |
| R4 + R6 | city-profile generators and module moves | no (a ratio computed as a composite gives the same doubles; checked by the oracle) | as R1 |

Every step recomputes all indicators on the next run, because the shared builtins code
changes. Doing them in one release costs one recompute.
