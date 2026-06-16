---
loader_class: OpenSpaceLoader
module: ghsci.loaders.builtins.open_space
integration_role: open_space
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [osm, region]
produces_feature_types: [open_space]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: OpenSpaceLoaderParams
parameters_fields:
  [feature_type_id, metric_crs, region_record_ref, source_record_ref_prefix]
expectation_set: OpenSpaceExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships, suite_failure_threshold]
---

# OpenSpaceLoader specification

## 1. Purpose

`OpenSpaceLoader` derives public **Areas of Open Space (AOS)** polygon features
from `OsmLoader`'s Standardized parquet, replicating the legacy GHSCI v0
algorithm (`process/subprocesses/_06_open_space_areas_setup.py` +
`osm_open_space.yml`). The "definition of open space" — tag criteria and
thresholds — lives in `loaders/builtins/_open_space_def.py` as a single
swappable block (`LEGACY`); the loader is the algorithm operating on that
definition. All geometric work runs in pure Python via shapely 2.x in a
projected metric CRS (the legacy thresholds are metric); DuckDB-spatial is used
only for the upstream parquet read and AOI clip.

## 2. Identity

- **Integration role** — `open_space`
- **Provider** — `derived` (no external fetch; consumes OsmLoader output)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region`, `osm`
- **Optional upstreams** — none
- **Produces** — feature type `open_space`; no relationships; no observations

## 3. Configuration parameters

`OpenSpaceLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `str` | — | always | The pre-registered `feature_type.id` for the `open_space` feature type (`geometry_family="polygon"`), stamped on every emitted feature row. |
| `region_record_ref` | `str` | `project_region` | — | Source-record-ref of the upstream region feature read as the AOI clip. |
| `metric_crs` | `str \| None` | `None` | — | Projected (metric) CRS for the legacy geometry math (areas in ha, the 800 m / 50 m / 0.4 ha / 1.5 ha thresholds, clustering). `None` auto-picks the region's local UTM zone. Must be projected and cover the region — validated via `assert_crs_covers`. |
| `source_record_ref_prefix` | `str` | `open_space` | — | Prefix for synthesized `source_record_ref` values — the representative OSM element (`<type>_<id>`) of each AOS is appended. |

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `OpenSpaceLoaderParams`.
2. Resolve the upstream `osm` loader's `standardized_asset` path (raises if
   absent) and read the upstream `region` feature matching `region_record_ref`
   as the AOI polygon (EPSG:4326).
3. Pick the metric CRS (`metric_crs`, else the region's local UTM); reproject
   every AOI polygon into it.
4. **Inclusion** — keep polygons matching the legacy inclusion criteria
   (`leisure`/`beach` present, `place=square`, `highway=pedestrian`, or
   `landuse`/`boundary` in the legacy sets).
5. **Exclusion-subtract** — subtract the union of excluded polygons
   (`military`/`agricultural`/`forestry` present, `access` in
   employee/no/private/…, `landuse` in military/industrial) from each open
   space; drop empties.
6. **Flags** — `area_ha`, `roundness` (= area / min-bounding-circle area, the
   legacy definition), min-bounding-circle diameter, `water_feature`,
   `linear_features` (pure water lines), the singular `linear_feature` rule
   `(area_ha>0.5 AND roundness<0.25) OR (waterway/river present)`, and
   `public_access` by tags (`public_not_in` AND `golf` null AND not water).
7. **acceptable_linear_feature** — re-admit a linear feature that sits within /
   strongly intersects (>20% area) / runs conjoint (>50 m shared boundary) to /
   is big enough to contain (>0.4 ha) a non-linear open space, when its
   bounding-circle diameter < 800 m.
8. **within_public corrections** — a private space inside a public one is
   `within_public` (it can bridge clusters); a public space inside a truly
   private one is demoted to not-public.
9. **Cluster → AOS** — dissolve touching/overlapping participating polygons
   into Areas of Open Space (legacy `ST_ClusterWithin(.001)`); unacceptable
   public linear features and pure water lines stay standalone.
10. **Emit public AOS** — for each AOS whose public area > 0.001 ha, emit one
    `open_space` `FeatureWrite`: a deterministic `uuid5` id keyed by the
    representative member, the full AOS geometry reprojected to EPSG:4326, and
    `attributes_json = {area_ha: <public area ha>, num_osm_elements: <n>}`.
    Return a `CuratedWriteBatch` with the collected features.

Only **public** AOS are emitted: the accessibility chain consumes only public
open space, and legacy's `aos_public` filter (`aos_ha_public > 0.001`) means
not-public-only AOS never produce destinations. `area_ha` carries the *public*
area (legacy `aos_ha_public`), which the accessibility "large park ≥ 1.5 ha"
gate reads.

`source_fingerprint` hashes the open-space **definition** (tag criteria +
thresholds, via `_open_space_def.fingerprint_material`) so any change to the
definition forces a fresh ingestion run. The OSM features arrive via the `osm`
upstream (its ingestion_run_id is already in the idempotency key); the loader
has no operator file input.

## 5. Validation & expectations

`OpenSpaceExpectations` sets `expected_min_features = 0` because synthetic test
AOIs may legitimately produce zero matches; real-city applies tighten this via
project config. `expected_min_observations`, `expected_min_relationships`, and
`suite_failure_threshold` keep their `ExpectationSet` defaults (`0`, `0`,
`0.2`).

## 6. Error conditions

All raised as `ValueError` (the runner re-raises uniformly as a loader registry
error):

- `metric_crs` set but empty, or set to a CRS that does not cover the region
  (geographic CRS / wrong UTM zone — `assert_crs_covers`).
- The upstream `osm` loader did not propagate a `standardized_asset`.
- The `region_record_ref` feature is absent from the upstream region loader's
  results.

## 7. Legacy parity

This loader **is** the legacy GHSCI v0 open-space definition — there is no "v2"
variant or per-project taxonomy any more. Equivalence is verified by
`tests/parity/test_open_space_las_palmas_parity.py`: it runs the loader on the
real Las Palmas OSM extract and greedy max-IoU-matches its public AOS against
the frozen legacy `aos_public` (733 features), and per-rule unit tests
(`tests/unit/test_open_space_loader.py`) pin each legacy criterion.

**Why parity is close but not bit-exact (measured 2026-06).** In the shipped
config (study region buffered by `region.buffer_m`, default 1600 m; computed in
the project metric CRS, EPSG:5635 for Las Palmas), the loader matches
**725/733 (98.9%) at mean IoU 0.994**. The parity test decomposes the gap:

- **AOI extent + CRS (reducible — a config choice, not a bug):** the legacy
  reference is over the 1600 m-buffered region; an unbuffered run is missing the
  buffer ring. The 1600 m buffer is global and wired to every acquisition loader
  (incl. open_space), so the shipped config pulls unmatched legacy area from
  **~100 ha to <1 ha** (the 95-ha outlier is a peripheral
  `leisure=nature_reserve` in the buffer ring).
- **Irreducible residual (~8/733):** **not** polygon detection — QuackOSM was
  verified to already polygonize the same area keys osm2pgsql does
  (leisure/landuse/natural/water/amenity/boundary; the handful it leaves as
  closed lines are `natural=cliff/coastline`, which both tools correctly treat
  as non-areas), so the polygon sets match. The residual is **multipolygon
  relation assembly** (osmium vs osm2pgsql's builder) + **GEOS-version floating
  point** (Shapely-GEOS vs PostGIS-GEOS). Bit-exact parity is impossible without
  re-adopting the legacy stack; the algorithm itself is faithful (matched pairs
  are ~identical).

No DuckDB-SQL transcription oracle is used — its `ST_MinimumBoundingCircle`
workarounds would themselves diverge from legacy's roundness, making it a less
faithful reference than the Shapely loader it would check.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
- Legacy reference: `global-indicators/process/subprocesses/_06_open_space_areas_setup.py`
