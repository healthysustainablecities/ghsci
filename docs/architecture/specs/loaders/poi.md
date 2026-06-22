---
loader_class: PoiLoader
module: ghsci.loaders.builtins.poi
integration_role: poi
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [osm, region]
produces_feature_types: [poi]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: PoiLoaderParams
parameters_fields:
  [feature_type_id, id_presets_dir, layer2_overlay_path, region_record_ref, source_record_ref_prefix, who_destinations_path]
expectation_set: PoiExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships, suite_failure_threshold]
---

# PoiLoader specification

## 1. Purpose

`PoiLoader` is the derived loader that turns `OsmLoader`'s
Standardized GeoParquet into curated POI features under a two-layer
destination taxonomy. Layer 1 is the optional vendored
`openstreetmap/id-tagging-schema` preset library, used only when YAML
rules reference `select_preset`; Layer 2 is the WHO Healthy Cities
destination overlay (`data/who_destinations.yaml`), with operator
overlays merged on top. Categorization is pure-Python: each category's
tag predicate is a Pydantic-validated `MatchExpression` tree, which
keeps results reproducible and audit-diffable across cities.

## 2. Identity

- **Integration role** — `poi`
- **Provider** — `derived` (no external fetch; consumes OsmLoader output)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region`, `osm`
- **Optional upstreams** — none
- **Produces** — feature type `poi`; no relationships; no observations

## 3. Configuration parameters

`PoiLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `str` | — | always | The pre-registered `feature_type.id` for the `poi` feature type, stamped on every emitted feature row. |
| `region_record_ref` | `str` | `project_region` | — | Source-record-ref of the upstream region feature used as the AOI clip. |
| `who_destinations_path` | `str \| None` | `None` | — | Override the packaged Layer 2 YAML. Rarely set — for tests or a project that needs an entirely custom destination set rather than an additive overlay. |
| `layer2_overlay_path` | `str \| None` | `None` | — | Path to an operator overlay YAML appended to the base Layer 2 categories. Overlay categories replace a base category of the same `id`; new ids extend. |
| `id_presets_dir` | `str \| None` | `None` | a rule uses `select_preset` | Path to a vendored `id-tagging-schema` release directory. Required only when a rule references `select_preset`; otherwise leave `None` — v1 ships no vendored release. |
| `source_record_ref_prefix` | `str` | `poi` | — | Prefix for synthesized `source_record_ref` values — the OSM element type and element id are appended (`poi_node_12345`). |

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `PoiLoaderParams`.
2. Resolve the upstream `osm` loader's `standardized_asset` path
   (raises if absent) and read the upstream `region` feature matching
   `region_record_ref` as the AOI polygon.
3. Load Layer 2 (packaged base plus optional operator overlay) into a
   flat category list; load the Layer 1 `PresetRegistry` only when
   `id_presets_dir` is set, then resolve any `select_preset` nodes.
4. Stream OSM objects from the GeoParquet via `spatial_session`,
   AOI-clipped, into `OsmRecord` instances — SQL pre-filters to rows
   carrying at least one tag key any rule references, and non-point
   sources are reduced to a representative point clipped to the AOI.
5. Classify records against every category (one OSM object may match
   multiple categories), then dedup within each category honoring
   `dedup_distance_m` + `prefer` via a haversine distance test.
6. Emit one `poi` `FeatureWrite` per surviving (category, record)
   pair with a deterministic `uuid5` id, the representative-point
   WKB geometry, and an `attributes_json` carrying the category,
   multilingual names, flattened address, and quality flags.
7. Return a `CuratedWriteBatch` with the collected features.

`source_fingerprint` (shipped) SHA-256-hashes the operator-supplied
taxonomy files this loader reads — `who_destinations_path`,
`layer2_overlay_path`, and every file under `id_presets_dir` (recursively,
in sorted order) — via the shared `ghsci.loaders._fingerprint.sha256_files`
helper, so a change to one at the same path forces a fresh ingestion run.
The OSM features themselves arrive via the `osm` upstream (its
ingestion_run_id is already in the idempotency key). When no operator paths
are set, the loader uses the packaged immutable taxonomies and returns a
stable constant (never `None`, per the runner contract).

## 5. Validation & expectations

`PoiExpectations` sets `expected_min_features = 0` because real apply
runs against tiny test AOIs may produce zero matches; end-to-end runs
against real cities tighten this via project config.
`expected_min_observations`, `expected_min_relationships`, and
`suite_failure_threshold` keep their `ExpectationSet` defaults (`0`,
`0`, `0.2`).

## 6. Error conditions

All raised as `ValueError` (the runner re-raises uniformly as a loader
registry error):

- The upstream `osm` loader did not propagate a `standardized_asset`.
- The `region_record_ref` feature is absent from the upstream region
  loader's results.
- A category rule references `select_preset` but no `id_presets_dir`
  was provided.
- An invalid `prefer` value (not `polygon` / `node` / `either`) in a
  Layer 2 category, surfaced during YAML model validation.

## 7. Legacy parity

`PoiLoader` is a v2-native loader — there is no `legacy_v0` taxonomy
toggle, because the WHO destinations overlay is itself the modern
destination model used by the Family 1 accessibility indicators.
Legacy parity for POI-driven indicators is handled at the indicator
layer via the published-default scoring parameters (one unified slug per
metric), not in the loader. The
`layer2_overlay_path` mechanism lets operators reproduce a
city-specific destination set additively without mutating the
packaged file.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`M8_PLAN.md`](../../M8_PLAN.md) — slice 3: the two-layer POI taxonomy
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
