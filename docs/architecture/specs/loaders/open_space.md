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
  [base_taxonomy, feature_type_id, overlay_path, region_record_ref, source_record_ref_prefix]
expectation_set: OpenSpaceExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships, suite_failure_threshold]
---

# OpenSpaceLoader specification

## 1. Purpose

`OpenSpaceLoader` derives Public Open Space (POS) polygon features
from `OsmLoader`'s Standardized parquet. It ports legacy GHSCI v0's
`osm_open_space.yml` + `_06_open_space_areas_setup.py` cascade into a
declarative, named-stage pipeline: a YAML-authored set of "kinds",
each of which walks an ordered chain of stages (inclusion, hard
exclusion, public-access cascade, water subtraction, linear-feature
filter, attribute computation, clustering) over the OSM polygons. The
geometric work — water subtraction, roundness filtering, clustering,
area computation — runs in pure Python via shapely 2.x; DuckDB-spatial
is used only for the upstream parquet read and AOI clip.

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
| `base_taxonomy` | `str` | `v2` | — | `"v2"` loads the packaged `data/who_open_space_v2.yaml` (OS Open Greenspace / PAD-US vocabularies, attrs before clustering); `"legacy_v0"` loads `data/who_open_space_legacy.yaml` for bit-exact replication of GHSCI v0. Validated — any other value raises. |
| `overlay_path` | `str \| None` | `None` | — | Path to an operator overlay YAML. Overlay kinds with the same `id` as a base kind REPLACE the base entry; new ids extend. |
| `source_record_ref_prefix` | `str` | `open_space` | — | Prefix for synthesized `source_record_ref` values — the OSM element type, element id, and kind id are appended. |

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `OpenSpaceLoaderParams`.
2. Resolve the upstream `osm` loader's `standardized_asset` path
   (raises if absent) and read the upstream `region` feature matching
   `region_record_ref` as the AOI polygon.
3. Load + validate the cascade YAML — the packaged base (`v2` or
   `legacy_v0`) merged with an optional operator overlay.
4. Stream all POLYGON / MULTIPOLYGON OSM features from the parquet,
   AOI-clipped, into `_Candidate` records via the `spatial_session`
   helper.
5. For each kind in the cascade, walk a deep copy of all candidates
   through the kind's `stage_order` chain (each stage is a pure-Python
   helper that filters / mutates the candidate list). Kinds are
   independent — one OSM polygon may match several kinds and is
   emitted once per match.
6. Resolve each kind's `function` (the kind id, or its
   `function_override` for the legacy single-`aos` mapping), then emit
   one `open_space` `FeatureWrite` per surviving candidate with a
   deterministic `uuid5` id, WKB-encoded geometry, and an
   `attributes_json` recording `kind_id`, `function`, `pub_access`,
   the OSM element identity, and any computed attributes.
7. Return a `CuratedWriteBatch` with the collected features.

`source_fingerprint` (shipped) SHA-256-hashes the operator-supplied
`overlay_path` YAML (via the shared
`ghsci.loaders._fingerprint.sha256_files` helper) so a change at the same
path forces a fresh ingestion run. The OSM features arrive via the `osm`
upstream (its ingestion_run_id is already in the idempotency key). When
`overlay_path` is unset the loader uses the packaged immutable base
taxonomy and returns a stable constant (never `None`, per the runner
contract).

## 5. Validation & expectations

`OpenSpaceExpectations` sets `expected_min_features = 0` because
synthetic test AOIs may legitimately produce zero matches; real-city
applies tighten this via project config. `expected_min_observations`,
`expected_min_relationships`, and `suite_failure_threshold` keep their
`ExpectationSet` defaults (`0`, `0`, `0.2`).

## 6. Error conditions

All raised as `ValueError` (the runner re-raises uniformly as a loader
registry error), except where noted:

- `base_taxonomy` not in `{"v2", "legacy_v0"}`.
- The upstream `osm` loader did not propagate a `standardized_asset`.
- The `region_record_ref` feature is absent from the upstream region
  loader's results.
- An unknown stage name in the YAML `stage_order`, or `stage_order`
  missing the mandatory `inclusion` stage.
- An unknown attribute helper name in an `attributes` stage.
- A `clustering.method` other than `cluster_within` / `none`.

## 7. Legacy parity

`base_taxonomy="legacy_v0"` loads `who_open_space_legacy.yaml`, which
replicates GHSCI v0's `osm_open_space.yml` cascade bit-for-bit:
cluster-before-attributes ordering, binary `OA`/`XA` public access
(no `RA`), and a single `aos` kind mapped to
`public_park_or_garden` via `function_override`. Operators porting
from v0 should run `legacy_v0` first for a zero result diff, then plan
a migration to the `v2` taxonomy on their own schedule. Modern v2
analyses use the default `base_taxonomy="v2"`.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`M8_PLAN.md`](../../M8_PLAN.md) — slice 5: the open-space cascade
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
