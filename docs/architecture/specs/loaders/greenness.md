---
loader_class: GreennessLoader
module: ghsci.loaders.builtins.greenness
integration_role: greenness
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [ndvi_year, open_space, raster_grid, region]
optional_upstream_loaders: [custom_areas]
produces_feature_types: []
produces_relationship_kinds: []
produces_observation_keys: [green_share, ndvi_green, ndvi_mean, ndvi_valid_share]
parameters_model: GreennessLoaderParams
parameters_fields:
  [ndvi_threshold, region_record_ref]
expectation_set: GreennessExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# GreennessLoader specification

## 1. Purpose

`GreennessLoader` measures the year's NDVI layer on features other loaders already made
(the open spaces, the grid cells, the region and the custom areas): the green-space
family (large public urban green space, LPUGS). The grid's values are grid layers
([ADR 0028](../../../adr/0028-grid-values-are-stored-as-raster-files.md)), the others
observations.
It reads no scene and builds no raster. The layer is built and kept by
[`NdviYearLoader`](ndvi_year.md), which this loader names as an upstream; the two profiles
of [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
and the two Earth Engine methods of
[ADR 0023](../../../adr/0023-green-index-from-earth-engine.md) (`reviewed`, `legacy_ee`,
`legacy_ee_scl`) are that loader's `method`, and this one reads from the layer which of
them built it.

## 2. Identity

- **Integration role** — `greenness`
- **Provider** — `derived` (reads the layer's file; no network, no download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`, `raster_grid`, `open_space`, `ndvi_year` (the layer)
- **Optional upstreams** — `custom_areas`: its areas are measured with the region, in
  the same zonal call (ADR 0021). A successful run without it (no area file, or that
  loader failed) writes nothing on the areas, so areas still current keep their last
  `green_share`; a year with nothing found retires every `green_share`, the areas'
  included (section 5); areas removed from the configuration are retired with their
  observations by provisioning
- **Produces** — no features or relationships; observations `ndvi_mean`,
  `ndvi_valid_share`, `ndvi_green` (open spaces; 1 when `ndvi_mean` ≥ `ndvi_threshold`, the
  LPUGS test, else 0), `ndvi_mean`, `green_share` (the region) and `green_share` (each
  custom area); and the grid layers `ndvi_mean` and `green_share`
- **Runs when** — always; the data source is registered with the `custom` role, as the
  other derived chain links
- **Fails how** — optional (`required=False`). It reaches no service itself. When the
  layer loader fails (a catalogue, image or Earth Engine outage, or no Earth Engine credential) this step is skipped: the phase
  succeeds with a warning, earlier values stay current, and the next run tries
  again. It never runs without its layer, so an outage is never read as "no scene"

## 3. Configuration parameters

`GreennessLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets
them from the `green_space` section. The method, the year, the cloud limit and the pixel
size are parameters of [`NdviYearLoader`](ndvi_year.md).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region, whose `ndvi_mean` and `green_share` are written. |
| `ndvi_threshold` | `float` (-1-1) | `0.2` | — | NDVI at or above which a pixel is green (published 0.2). |

## 4. Behavior

The loader is keyed on what its upstreams stored (ADR 0016), the layer's feature
included: a new scene, another year or another method replaces that feature and runs
`derive` again; a layer found as it was leaves this loader reused. The output manifest
digests the grid layers and the observations, resolving the types of the features these
sit on from the store, so a store that moved (green space off, then on) also runs
`derive` again.

The single `derive` step:

1. Read the region feature (`region_record_ref`) from the upstream region loader, and
   the layer from the `ndvi_year` feature: its file, its key, its method, its period.
2. A layer with no file (no scene that year): write no value, retire what an
   earlier run wrote (section 5), `details_json.outcome = "no_scenes"`.
3. Zonal statistics on the layer's file.
   - `reviewed`: exactextract, coverage-weighted, the geometries reprojected into the
     composite's CRS: per geometry the mean NDVI over valid pixels, the valid share of
     its area, and the share of its valid pixels at or above `ndvi_threshold`.
   - `legacy_ee`, `legacy_ee_scl`: over the pixels whose centre is inside the geometry,
     unweighted (`ST_Clip` in legacy; `ghsci.imagery.green_ee.centre_means`). An open space is
     measured on its public part where the open-space loader kept one
     (`public_geometry_wkb_hex`, legacy's `geom_public`); `reviewed` measures the whole
     area.

   No valid pixel on any open space, cell or the region (the custom areas never decide
   it): no value, retire what an earlier run wrote (section 5),
   `outcome = "no_clear_pixel"`.
4. Write the observations (a geometry with no valid pixel gets `quality_flag="null"`)
   and the two grid layers (a cell with none is null). Their lineage holds the year (the
   first year of the layer's period) and the first 16 characters of the layer's key. `details_json` repeats from the layer what the report
   reads: the method, the year, the scenes found, the CRS, the pixel size, the scene
   ids, `scenes_with_clear_pixels` (null under Earth Engine, which does not say); and
   adds the median clear observations per pixel and the outcome. Whether the composite
   was built or found, the recipe version and the catalogue address are in the layer
   loader's details.

`tests/unit/test_imagery_value_pins.py` pins the values on synthetic scenes;
`tests/unit/test_legacy_ee_fixtures.py` holds the parks' means and the green share to the
seven reference runs in `tests/fixtures/legacy_ee`, on legacy's own raster; and
`tests/integration/test_green_space_earth_engine_live.py` (skipped without
`GHSCI_EARTH_ENGINE__PROJECT`) asks Earth Engine for the seven cities on 2025 and requires
legacy's raster and green parks.

## 5. Validation & expectations

`GreennessExpectations.expected_min_observations = 0`: a year with no clear scene
writes none, and the indicators that need them are then not scheduled.

Such a run's batch is empty, but it sits on features other loaders keep, so it would
replace nothing and leave another year's values current. It names every scope it writes
in `retired_observation_scopes` and `retired_grid_layers` instead: the apply removes the two grid layers and
retires the observations of those keys (by attribute key, so every `green_share` goes,
the custom areas' included, whether or not `custom_areas` ran), moving their
generations, and the output manifest digests the emptied scopes. So an identical
re-apply writes nothing, and a return to that year after a good one retires them again.

## 6. Error conditions

- The region ref is absent from the upstream region loader's results (`ValueError`
  from `_upstreams.region_feature`).
- The `ndvi_year` upstream holds no layer feature, or more than one (`ValueError` from
  `ghsci.loaders.builtins._imagery_layers.Layer.from_upstream`).
- The layer's file cannot be read (`rasterio.errors.RasterioIOError`). The runner
  rebuilds a missing file before this loader runs, so this is a damaged store.

Errors of the scene search and of the composite are [`NdviYearLoader`](ndvi_year.md)'s.

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Extraction from the `ndvi_year` layer, the zonal rules of `reviewed` and of the Earth Engine methods | Shipped |
| LPUGS access indicators (destination `large_public_green_space`, reading `ndvi_green`) | Shipped |

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [ADR 0023](../../../adr/0023-green-index-from-earth-engine.md)
- [`ndvi_year.md`](ndvi_year.md) — the layer this loader reads
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
