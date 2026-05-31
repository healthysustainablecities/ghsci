---
loader_class: RegionLoader
module: ghsci.loaders.builtins.region
integration_role: region
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: []
optional_upstream_loaders: []
produces_feature_types: [region]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: RegionLoaderParams
parameters_fields: [bbox, crs, feature_type_id, kind, region_file, urban_clip]
expectation_set: RegionExpectations
expectation_fields:
  [
    expected_min_features,
    expected_min_observations,
    expected_min_relationships,
    suite_failure_threshold,
  ]
---

# RegionLoader specification

> **Status note.** The YAML front matter above describes the **shipped**
> code and is enforced by `tests/unit/test_loader_spec_parity.py`. This
> spec also describes **planned** behavior — the `place` mode and broader
> file-format support — in the prose below. Planned items are tagged
> `Planned`; they are intentionally absent from the front matter until
> they ship. See §10.

## 1. Purpose

`RegionLoader` is the **root derived loader**: it consumes the project's
region intent (from `ProjectConfig`, passed in `ctx.params`) and writes a
single `region` feature to `curated.feature`. The region is the spatial
anchor every downstream loader (grid, raster grid, network, …) reads to
bound its work. It has no upstream loader — it reads project config, not
another loader's output.

A project region can be acquired three ways, selected by `kind`:

- **`bounds`** — a rectangular bounding box. *Implemented.*
- **`file`** — a polygon read from a standard geometry file. *Implemented*
  for `geopandas.read_file` formats; GeoParquet / GeoArrow support is
  *Planned* (§9, §10).
- **`place`** — a place-name string geocoded into an administrative-
  boundary polygon via an online service. *Planned* (§9, §10).

All three modes produce the **same output** — one `region` feature in the
`vector_v1` contract. They differ only in how the polygon is *acquired*.

## 2. Identity

- **Integration role** — `region`
- **Provider** — `derived` (no external fetch; consumes project intent —
  this holds for the `place` mode too, see §9)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — none (root derived loader)
- **Optional upstreams** — none
- **Produces** — feature type `region`; no relationships; no observations

## 3. Configuration parameters

`RegionLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The **Status**
column marks whether a field is shipped or planned; planned fields are
described here but are not yet on the model or in the front matter.

| Field | Type | Default | Required when | Status | Semantics |
| ----- | ---- | ------- | ------------- | ------ | --------- |
| `kind` | `str` | `bounds` | always | Implemented (`bounds`, `file`); `place` Planned | `"bounds"`, `"file"`, or `"place"`. Selects the acquisition strategy. |
| `bbox` | `tuple[float,float,float,float] \| None` | `None` | `kind="bounds"` | Implemented | `(lon_min, lat_min, lon_max, lat_max)` in `crs`. |
| `crs` | `str` | `EPSG:4326` | — | Implemented | v1 stores all geometry as EPSG:4326. A non-4326 `bbox` is rejected; file regions auto-reproject. |
| `region_file` | `RegionFromFileSpec \| None` | `None` | `kind="file"` | Implemented | Polygon read from disk — `polygon_path`, optional `layer`, optional pandas `where` filter. |
| `feature_type_id` | `str` | — | always | Implemented | The pre-registered `feature_type.id` for `region`, stamped on the feature row. |
| `urban_clip` | `UrbanClipSpec \| None` | `None` | — | Implemented | When set, intersect the base region with an urban-centre polygon — `polygon_path`, optional `layer`, optional `where`. |
| `region_place` | `RegionFromPlaceSpec \| None` | `None` | `kind="place"` | **Planned** | The geocoding request: a `query` place-name string, plus optional `service` (geocoder backend) and `which_result` (disambiguation index). Mirrors `RegionFromPlace.query` in `src/ghsci/settings/region.py`. |

The `kind`-consistency model validator enforces the combinations: `bounds`
requires `bbox` and rejects `region_file` (and rejects a non-4326 `crs`);
`file` requires `region_file` and rejects `bbox`. When `place` ships it
will require `region_place` and reject both `bbox` and `region_file`.
`bbox` lon/lat must be ordered and within `[-180,180]` / `[-90,90]`.

## 4. Behavior

`derive` is a dispatch over three **acquisition strategies** (one
`RegionSource` per `kind`); all converge on the same feature-emission tail:

1. Validate `ctx.params` into `RegionLoaderParams`.
2. Acquire the base polygon via the strategy selected by `kind`:
   - **`bounds`** (`BoundsRegionSource`) — `shapely.geometry.box(*bbox)`.
   - **`file`** (`FileRegionSource`) — `_read_polygon_from_file()`:
     geopandas read, optional `layer` + `where` filter, reproject to
     EPSG:4326, union all rows into one (Multi)Polygon. *Planned:* dispatch
     on file extension so GeoParquet (`.parquet`) and GeoArrow / Feather
     (`.arrow`, `.feather`) are read via `read_parquet` / `read_feather`
     instead of `read_file` (§9).
   - **`place`** (`PlaceRegionSource`) — *Planned.* Geocode `region_place`
     via the `GeocodingService` port (§9): resolve the place name to an
     administrative-boundary polygon, cache the geocoder response in the
     content-addressed Raw zone, and reproject to EPSG:4326.
3. If `urban_clip` is set, read the urban polygon the same way and
   intersect it with the base region; `_coerce_to_polygonal` drops any
   non-areal slivers from the intersection result.
4. WKB-encode the polygon and emit one `region` `FeatureWrite` with
   `valid_from = ctx.started_at`, an `attributes_json` recording `crs`,
   `kind`, and the bbox / file / place / urban-clip provenance, and the
   fixed `source_record_ref` `"project_region"` (the module constant
   `REGION_SOURCE_RECORD_REF` — downstream loaders join to the region on
   this value; v1 has one region per project so it is not configurable).
5. Return a `CuratedWriteBatch` with that single feature.

## 5. Validation & expectations

`RegionExpectations` sets `expected_min_features = 1` — a v1 region
project has exactly one region feature. This is a backstop: `derive`
either returns exactly one feature or raises before this check.
`expected_min_observations`, `expected_min_relationships`, and
`suite_failure_threshold` keep their `ExpectationSet` defaults (`0`, `0`,
`0.2`).

## 6. Error conditions

All raised as `ValueError` (the runner re-raises uniformly as a loader
registry error):

- Invalid `kind`, or a `kind` / `bbox` / `region_file` combination the
  model validator rejects.
- `bbox` out of lon/lat range or with reversed bounds.
- A `where` filter matching zero rows in the polygon file.
- An intersection or file union that yields no polygonal area (empty, or
  only lines/points) — typically a wrong polygon file or `where` filter,
  or two polygons that only touch at their boundary.

*Planned* error conditions for the unbuilt modes:

- **`file`** — an unsupported / unrecognised file extension once
  extension-based format dispatch lands.
- **`place`** — the geocoder returns **zero matches** for the query; the
  geocoder returns an **ambiguous** result and no `which_result` was given
  to disambiguate; the geocoding service **times out** or is unreachable;
  the resolved geometry is a point, not an areal boundary.

## 7. Legacy parity

`urban_clip` reproduces legacy GHSCI v0's `urban_intersection: true` YAML
flag: the study region becomes the intersection of the base region and a
GHS Urban Centres Database polygon. For Las Palmas this drops the rural
periphery and shifts region-level population from the full-municipal
~401,346 to the urban ~333,051. The `where` field mirrors legacy
`urban_query`. Modern v2 analyses leave `urban_clip` unset.

Legacy v0 defined the study region from a **static municipal-boundary
polygon file** (the `file` mode), never by geocoding a place name. The
`place` mode is a modern v2 convenience with no legacy analogue.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`19_POPULATION_VERTICAL_SLICE.md`](../../19_POPULATION_VERTICAL_SLICE.md) — curated features and the population workflow
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
- `src/ghsci/settings/region.py` — the `RegionDefinition` tagged union (`RegionFromBounds` / `RegionFromFile` / `RegionFromPlace`)

## 9. Design rationale & modularity

### One loader, three strategies — not three loaders

The three region-definition modes are implemented as **one `RegionLoader`
with internal acquisition strategies**, not as separate loader classes.
This is a deliberate decision:

- **The orchestration model allows exactly one loader per role.** The
  loader registry keys on `(provider, integration_role)`, and the DAG
  builder raises if more than one loader fills a role
  (`src/ghsci/loaders/dag.py`). Every downstream loader declares
  `upstream_loaders=["region"]` — a single role. Three loaders sharing the
  `region` role would either collide in the registry or force the resolver
  to disambiguate, which the architecture does not support.
- **The output contract is identical across modes.** Every mode produces
  one `region` feature in the `vector_v1` contract. The modes differ only
  in *how the polygon is acquired*. When components share an output
  contract and vary only in one step, the industry-standard structure is
  the **Strategy pattern** — pluggable strategy objects behind one stable
  interface — not a class per variant (which would be class explosion).
- **There is precedent in the codebase.** `RasterGridLoader` already uses
  this shape: one loader, a `grid_method` switch selecting one of three
  internal grid-construction strategies.

The recommended internal shape: a small `RegionSource` protocol with
`BoundsRegionSource`, `FileRegionSource`, and `PlaceRegionSource`
implementations, each independently unit-testable, dispatched by `kind` in
`derive`. The loader contract — role, provider, produced feature,
expectations — stays single and stable regardless of mode.

### The `place` mode and the network-fetch question

`place` is the one mode that touches the network (geocoding). The data
pipeline normally associates an external fetch with `provider != "derived"`
and a `raw_fetch` transformation step. The recommendation here is to
**keep `RegionLoader` `provider="derived"`**: the region is project
*intent*, and geocoding is an internal resolution detail, not a managed
external data source the catalog tracks. To keep this honest and
reproducible:

- Encapsulate geocoding behind a small **`GeocodingService` port** — a
  narrow interface with one real adapter and one fake. This makes the
  `place` mode mockable and **offline-testable** (Tier 1–3), and lets the
  geocoder backend be swapped without touching the loader.
- **Recommended adapter:** OSM **Nominatim** via `osmnx.geocode_to_gdf`.
  `osmnx` is already a dependency, and `geocode_to_gdf` returns
  administrative-boundary *polygons* (not just centroid points), which is
  exactly what a region needs.
- **Cache + fingerprint the geocoder response.** Write the raw geocoder
  response to the content-addressed Raw zone and add a `source_fingerprint`
  keyed on the response bytes, so a re-apply is deterministic and a changed
  upstream boundary is detected (the pattern `OsmLoader`'s auto-fetch
  already follows).

### File-format support for the `file` mode

Today `_read_polygon_from_file` calls `geopandas.read_file`, which (via
GDAL / pyogrio) covers GeoJSON, GeoPackage, Shapefile, FlatGeobuf, GML,
KML, and similar. **GeoParquet and GeoArrow / Feather are not read by
`read_file`** — geopandas reads those through `read_parquet` /
`read_feather`. The planned extension is **extension-based dispatch** in
`_read_polygon_from_file`: `.parquet` → `read_parquet`, `.arrow` /
`.feather` → `read_feather`, everything else → `read_file`. `pyarrow` is
already a dependency, so no new package is required.

### `source_fingerprint`

`RegionLoader.source_fingerprint` hashes the bytes of every external polygon
file it reads — the `kind="file"` `region_file.polygon_path` and the
`urban_clip.polygon_path` (in that order) — via the shared
`ghsci.loaders._fingerprint.sha256_files` helper. `kind="bounds"` with no
`urban_clip` reads no files, so its fingerprint is a stable SHA-256 over the
region-defining params (`kind`, `bbox`, `crs`). The method never returns
`None`, per the runner contract: a missing file raises rather than collapsing
the idempotency key to params-only. The geocoder-response fingerprint for the
unbuilt `kind="place"` mode remains Planned (§10).

### Alternatives rejected

- **Three separate loader classes** (`BoundsRegionLoader`, …) — rejected:
  breaks the one-loader-per-role registry/DAG model (above).
- **Distinct integration roles** (`region_bounds`, `region_file`, …) —
  rejected: every downstream loader hard-codes `upstream_loaders=["region"]`;
  splitting the role would cascade through the whole loader graph.
- **`place` as an external-provider loader** (`provider="Nominatim"`,
  `raw_fetch` step) — rejected: it would split the `region` role across two
  providers and surface geocoding as a catalog-tracked data source. The
  `GeocodingService` port achieves the reproducibility benefit without the
  structural cost.

## 10. Status & roadmap

| Capability | Status | Notes |
| ---------- | ------ | ----- |
| `kind="bounds"` | **Shipped** | Bounding box; modern v2 default. |
| `kind="file"` | **Shipped** | `geopandas.read_file` formats (GeoJSON, GPKG, Shapefile, FlatGeobuf, …). |
| `file` GeoParquet / GeoArrow | **Planned** | Extension-based dispatch to `read_parquet` / `read_feather` (§9). |
| `kind="place"` | **Planned** | Geocoding via the `GeocodingService` port; Nominatim adapter (§9). |
| `place_query` parameter | **Planned** | `RegionFromPlaceSpec` on `RegionLoaderParams`; settings-layer `RegionFromPlace` already exists. |
| `RegionLoader.source_fingerprint` | **Shipped** | Hashes `region_file` + `urban_clip` file bytes (shared `sha256_files`); params-hash for `bounds`. Geocoder-response fingerprint for `place` still Planned (§9). |
| Resolver `place` gate | **Planned** | `resolver.py` currently rejects `kind="place"`; un-gate when the mode ships. |

When a `Planned` row ships, move it to **Shipped**, update the prose, and —
if it adds a parameter — add the field to `RegionLoaderParams` **and** to
this spec's front matter (`parameters_fields`) in the same PR, so
`test_loader_spec_parity.py` stays green.
