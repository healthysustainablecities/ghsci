---
loader_class: LandsatHotSeasonLoader
module: ghsci.loaders.builtins.hot_season
integration_role: landsat_hot_season
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [heat_season, region]
optional_upstream_loaders: []
produces_feature_types: [landsat_hot_season]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: HotSeasonParams
parameters_fields:
  [acquisition_bounds, acquisition_region_record_ref, albedo_source, buffered_wkt, feature_type_id, legacy_scale_m, method, metric_crs, region_record_ref, region_wkt, window, year]
expectation_set: HotSeasonExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# LandsatHotSeasonLoader specification

## 1. Purpose

`LandsatHotSeasonLoader` is a layer loader: it builds legacy's hot-season Landsat 8
composite of land surface temperature and albedo over [`heat_season`](heat_season.md)'s
window, keeps it as files of the project, and emits one feature that points to them. It
writes no observation. [`UrbanHeatLoader`](urban_heat.md) names it as an upstream and
reads the files, with [`S2HotSeasonLoader`](s2_hot_season.md)'s. The two hot-season
loaders share one module, `ghsci.loaders.builtins.hot_season`, and everything but the
sensor: the season, the methods, the files, the pin and the sentinel are specified in
[`s2_hot_season.md`](s2_hot_season.md) and hold here unchanged.

## 2. Identity

- **Integration role** — `landsat_hot_season`
- **Provider** — `derived` (searches the scene catalogue or Earth Engine before the reuse
  key, and reads the scenes during `derive`; no download task)
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`, `heat_season`
- **Produces** — exactly one feature of type `landsat_hot_season` (`source_record_ref`
  `landsat_hot_season`), the layer's sentinel; no relationships, no observations
- **Runs when** — every project, under the project's heat method; the data source is
  registered with the `custom` role and is not credited (the credit for the imagery is on
  the `urban_heat` source)
- **Fails how** — optional (`required=False`), as `s2_hot_season`

## 3. Configuration parameters

`HotSeasonParams` (Pydantic v2, `extra="forbid"`, frozen), which the two hot-season
loaders share: every field of [`s2_hot_season.md`](s2_hot_season.md) section 3 but its
last three (`stac_url`, `collection`, `max_scene_cloud_pct`), with the same semantics.
The catalogue is Microsoft Planetary Computer's and the collection `landsat-c2-l2`,
neither a parameter (`ghsci.imagery.landsat`).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `UUID` | — | always | The `landsat_hot_season` feature type. |
| `method` | `legacy_open` \| `legacy_ee` | — | always | As `s2_hot_season`. |
| `region_record_ref` | `str` | `project_region` | — | As `s2_hot_season`. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | As `s2_hot_season`. |
| `year`, `window`, `metric_crs`, `legacy_scale_m` | | `None` | — | Injected from `heat_season`. Not settings. |
| `acquisition_bounds`, `region_wkt`, `buffered_wkt` | | `None` | — | Injected. Not settings. |
| `albedo_source` | `toa` \| `sr` \| `None` | `None` | — | Injected: `toa` (top-of-atmosphere) under `legacy_ee` or with a USGS account, else `sr` (surface reflectance). |

## 4. Behavior

As `s2_hot_season`, with Landsat 8 alone (legacy's) and its albedo:

- `legacy_open`: every Landsat 8 scene of the window over the acquisition bounds from
  Planetary Computer's `landsat-c2-l2`, read as Earth Engine reads them
  (`ghsci.imagery.legacy_heat`). Temperature is Level-2. Under `albedo_source = "toa"`
  the albedo is top-of-atmosphere from USGS (`ghsci.imagery.usgs`), which also serves the
  Landsat 8 scenes of the window Planetary Computer lacks; under `sr` it is surface
  reflectance and the scenes Planetary Computer lacks are named in the feature
  (`not_read_without_usgs`).
- `legacy_ee`: legacy's expressions on Earth Engine (`ghsci.imagery.heat_ee`), Level-2
  temperature (`landsat_lst`) and top-of-atmosphere albedo (`landsat_toa`).

The bands are `lst`, `lst_mask`, `albedo`, `albedo_mask`. The pin also holds, when the
albedo is read from USGS, the scenes USGS lists and those Planetary Computer lacks, so a
scene USGS adds or withdraws moves the pin and the file.

## 5. Validation & expectations

`HotSeasonExpectations.expected_min_features = 1`.

## 6. Error conditions

As `s2_hot_season`, and:

- A pin that reads albedo from USGS with no USGS account set (`ValueError` naming
  `GHSCI_USGS__USERNAME`, `GHSCI_USGS__M2M_TOKEN`).
- A signed-URL request to Planetary Computer that fails (`httpx.HTTPError`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Legacy's temperature and albedo, open and Earth Engine, on legacy's grids | Built |
| USGS for top-of-atmosphere albedo and the scenes Planetary Computer lacks | Built |
| The layer on the map and on the Data page | Planned (stages 3 and 4 of the design) |

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
