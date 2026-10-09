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
  [conflation, feature_type_id, id_presets_dir, layer2_overlay_path, metric_crs, osm_model, region_record_ref, source_record_ref_prefix, who_destinations_path]
expectation_set: PoiExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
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
| `osm_model` | `Literal["ghsci","legacy"]` | `ghsci` | — | How a destination is made from an OSM element. `ghsci`: a node as it is, a way or relation as a point on its surface clipped to the AOI, one per element, lines included. `legacy`: as legacy GHSCI's osm2pgsql import presents OSM to `_05`: nodes and areas only; an area split into its outer rings, one destination per ring (`_part0`, `_part1`, … after the category in the `source_record_ref`), each at the centroid of the whole ring in `metric_crs` (never clipped); and no `supermarket` tag. Resolver-owned from the methodology (`destination_osm_model`); left out of the dump while `ghsci`. |
| `metric_crs` | `str \| None` | `None` | — | The projected CRS the `legacy` model takes centroids in (the project's `metric_crs`); `None` picks the local UTM zone from the AOI. Left out of the dump while `None`. |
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
   sources are reduced to a representative point clipped to the AOI
   (the `legacy` `osm_model` instead drops lines, splits an area into its
   outer rings and takes each ring's centroid in the metric CRS).
5. Classify records against every category (one OSM object may match
   multiple categories), then apply the **conflation strategy**
   (`params.conflation`; a single removable seam in `derive`):
   - `evidence` (the loader's own default; the project's `poi.conflation` setting defaults to `none`, as in legacy GHSCI) — `_poi_conflation.conflate`: merge ONLY provable
     same-venue twins. R1: a node whose ORIGINAL geometry lies inside a
     same-category polygon AND names are compatible (exact normalized
     equality, one side unnamed, or a shared strong identifier —
     `wikidata`/website/phone/`ref`; substring is NOT identity). R2: exact
     normalized name equality within `dedup_distance_m` PLUS a second
     identity signal (same `addr:street`+`housenumber`, `brand`+`branch`,
     website/phone); exact name alone only flags `possible_duplicate`.
     R3 (PT categories, detected via `public_transport`/`railway` rule
     keys): platform ↔ stop_position ≤10 m merge (PTv2: one stop, two
     descriptions), 10–30 m only with equal name/`ref`; same-kind pairs
     NEVER merge (opposite-direction stops are distinct); stations/ferry
     terminals never absorb or merge. Deterministic: canonical ordering +
     precomputed evidence edges + direct-edge absorption only (no
     transitive chains); survivors carry audit provenance
     (`merged_duplicate_refs`, `merge_rule_ids`,
     `quality_flags.merged_duplicates_count`, `possible_duplicate_refs`)
     and union missing name/`addr:*`/`opening_hours`/`wheelchair` from
     absorbed twins. Default is KEEP — for nearest-destination
     accessibility, deleting a real venue is strictly worse than keeping a
     true twin. Rationale + SOTA grounding: POI-conflation literature
     (arXiv:2310.15320, arXiv:2109.06073 — multi-attribute matching,
     never distance alone) and OSM Conflation doctrine (flag, don't
     auto-delete). Replaces the earlier blind-radius dedup, which measured
     on Las Palmas deleted mostly REAL venues (32/40 dropped shops had
     different names; 72/105 dropped PT elements were opposite-direction
     stop pairs) — legacy v0 (no dedup) instead double-counts true twins.
     `public_transport=stop_area` relation grouping is accepted as pair
     evidence when a membership resolver supplies it (QuackOSM's parquet
     carries no relation members, so the v1 pipeline uses the geometric
     fallback).
   - `none` — emit every matched element raw (legacy-v0-equivalent
     counting; the parity-comparison mode).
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
`expected_min_observations` and `expected_min_relationships` keep their
`ExpectationSet` defaults (`0`, `0`).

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

## 7. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`M8_PLAN.md`](../../M8_PLAN.md) — slice 3: the two-layer POI taxonomy
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
