---
loader_class: OpenSpaceLoader
module: ghsci.loaders.builtins.open_space
integration_role: open_space
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [osm, region]
optional_upstream_loaders: []
produces_feature_types: [open_space]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: OpenSpaceLoaderParams
parameters_fields:
  [feature_type_id, metric_crs, osm_model, region_record_ref, source_record_ref_prefix, threshold]
expectation_set: OpenSpaceExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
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
| `osm_model` | `Literal["ghsci","legacy"]` | `ghsci` | — | How OSM becomes areas of open space. `ghsci`: each OSM element is one polygon with every tag it carries. `legacy`: as legacy GHSCI's osm2pgsql import presents OSM to `_06`: a multipolygon is one polygon per outer ring (`_part0`, `_part1`, … after the representative element in the `source_record_ref` when there are several), each with its own flags; tags osm2pgsql leaves empty are never seen (`playground`, `golf`, `river`, …); roundness and diameter use PostGIS's 192-sided bounding circle; clusters join polygons within 1 mm; a polygon the exclusion mask left in several parts takes part in the clustering but is lost from the area; and every exterior ring runs counter-clockwise from its westernmost vertex, with the mask overlay applied only to polygons that truly intersect it, so the 20 m entry points of a single-polygon area begin where legacy's do. Resolver-owned from the methodology (`destination_osm_model`); left out of the dump while `ghsci`. |
| `source_record_ref_prefix` | `str` | `open_space` | — | Prefix for synthesized `source_record_ref` values — the representative OSM element (`<type>_<id>`) of each AOS is appended. |
| `threshold` | `Threshold` | `{enabled:false}` | — | Minimum public area (hectares) filter on the stamped `area_ha`, applied in the ingestion **Filter phase**. Off by default (every detected open space kept); advanced setting. |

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
    `attributes_json = {area_ha: <public area ha>, num_osm_elements: <n>}`, plus
    `public_geometry_wkb_hex` (EPSG:4326) only where the public part is smaller
    than the area: legacy's `geom_public`. It is never a GeoJSON property.
    Return a `CuratedWriteBatch` with the collected features.

Under `osm_model: legacy` the same steps run on what legacy's osm2pgsql import
would have written, in this order:

- each polygon's exterior ring is put in osm2pgsql's order: counter-clockwise,
  starting at its westernmost vertex (lowest longitude, then latitude), in
  EPSG:4326, before reprojection (`_osm2pgsql_ring_order`);
- tags osm2pgsql leaves empty are dropped and a multipolygon is split into one
  polygon per outer ring (`_part<N>` in the `source_record_ref` when there are
  several);
- the exclusion mask is subtracted only from polygons that truly intersect it
  (legacy's `WHERE ST_Intersects`); an overlay on any other polygon would
  reorder its ring and move the entry points derived from it;
- roundness and diameter use PostGIS's 192-sided bounding circle, clusters join
  polygons within 1 mm, and a polygon cut into several parts by the mask clusters
  with its neighbours but is dropped from the area (legacy's join on identical
  geometry never finds it).

What is not reproduced: the start of the ring of an area made of several
polygons, which GEOS sets (legacy's PostGIS ran GEOS 3.9.0's overlay, shapely
GEOS 3.13's OverlayNG; same vertices and direction, a different first vertex in
about 40 % of rings), and the ways legacy's `osmconvert` extract cut at the edge
of the buffered region.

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
project config. `expected_min_observations` and `expected_min_relationships` keep their
`ExpectationSet` defaults (`0`, `0`).

## 6. Error conditions

All raised as `ValueError` (the runner re-raises uniformly as a loader registry
error):

- `metric_crs` set but empty, or set to a CRS that does not cover the region
  (geographic CRS / wrong UTM zone / a world CRS that stretches distances there,
  such as Web Mercator away from the equator — `assert_crs_covers`).
- The upstream `osm` loader did not propagate a `standardized_asset`.
- The `region_record_ref` feature is absent from the upstream region loader's
  results.

## 7. Definition is fixed (no per-project taxonomy)

This loader implements the single canonical open-space definition — there is no
per-project taxonomy variant. Per-rule unit tests
(`tests/unit/test_open_space_loader.py`) pin each criterion of the definition.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
