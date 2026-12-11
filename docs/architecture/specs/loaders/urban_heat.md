---
loader_class: UrbanHeatLoader
module: ghsci.loaders.builtins.urban_heat
integration_role: urban_heat
provider: derived
standardized_contract: raster_v1
transformation_steps: [derive]
upstream_loaders: [landsat_hot_season, raster_grid, region, s2_hot_season]
optional_upstream_loaders: [heat_season]
produces_feature_types: []
produces_relationship_kinds: []
produces_observation_keys: [albedo, albedo_cell, cdr, heat_land_share, hot_season_end, hot_season_start, imr, lcz_rank, legacy_adaptive_capability_index, legacy_exposure_index, legacy_guhvi, legacy_guhvi_class, legacy_sensitivity_index, lst_c, lst_c_cell, ndbi, ndbi_cell, ndvi_hot, ndvi_hot_cell, pop_density, popv_pct, shdi]
parameters_model: UrbanHeatLoaderParams
parameters_fields:
  [
    acquisition_region_record_ref,
    age_countries,
    buffer_m,
    buffered_wkt,
    fetch_cache_dir,
    legacy_scale_m,
    method,
    metric_crs,
    population_sha256,
    region_record_ref,
    region_wkt,
    scale_m,
    window,
    year,
  ]
expectation_set: UrbanHeatExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# UrbanHeatLoader specification

## 1. Purpose

`UrbanHeatLoader` measures the satellite, land and population inputs of the urban heat
vulnerability index (GUHVI) and writes them as observations on the project's grid cells and
region, in the reviewed profile of [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md).
The index comes next.

It searches no scene and builds no composite: the two hot-season rasters are layers, each
built by a loader of its own, [`LandsatHotSeasonLoader`](landsat_hot_season.md) and
[`S2HotSeasonLoader`](s2_hot_season.md), which this loader names as upstreams and reads
through `ghsci.imagery.layers.Layer`. The season is theirs too.

## 2. Identity

- **Integration role** — `urban_heat`
- **Provider** — `derived` (downloads the age structure when it resolves its sources and
  reads the zone map over HTTP during `derive`; no download task), and GRDI from a copy the
  deployment keeps
- **Standardized contract** — `raster_v1`
- **Required upstreams** — `region`, `raster_grid`, `landsat_hot_season`, `s2_hot_season`
- **Optional upstreams** — `heat_season` (read under the legacy methods only)
- **Produces** — no features or relationships; observations `lst_c` (°C), `albedo`,
  `ndvi_hot`, `ndbi`, `pop_density` (people per km²), `lcz_rank` (1 to 17), `popv_pct` (percent)
  `cdr` (children per 100 people aged 15 to 64), `shdi` and `imr` (0 to 100, higher meaning
  more deprived) and `heat_land_share` (0 to 1) on grid cells, the four satellite layers again
  on each cell's own pixels (`lst_c_cell`, `albedo_cell`, `ndvi_hot_cell`, `ndbi_cell`), and `hot_season_start`,
  `hot_season_end` (text, ISO dates; the end is the day after the season) on the region
- **Runs when** — always; the data source is registered with the `custom` role, as the
  other derived chain links
- **Fails how** — optional (`required=False`). A catalogue, climate or image outage fails a
  layer loader, and this step is skipped: it never runs without its layers, so a missing layer
  is not read as a season with no scene. An outage of the zone map or the age structure fails
  this step. Either way the phase succeeds with a warning, earlier observations stay current,
  and the next run tries again

## 3. Configuration parameters

`UrbanHeatLoaderParams` (Pydantic v2, `extra="forbid"`, frozen). The resolver sets them from the
`urban_heat` section.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `year` | `int` (2017-2100) | — | always | The year of the age structure. Resolver: `urban_heat.year`, else the project's target year. The season is the layers', and can be an earlier year's. |
| `scale_m` | `float` > 0 | `1000` | — | Side of the squares each layer is averaged over (published 1 km). |
| `metric_crs` | `str` \| `None` | `None` | — | The CRS of those squares, or the region's own UTM zone. The resolver does not set it: in the region's UTM zone the squares are in the scenes' CRS and do not move with the project's. |
| `region_record_ref` | `str` | `project_region` | — | The unbuffered region: where the season is written. |
| `acquisition_region_record_ref` | `str` | `project_region` | — | The region the layers cover, over which the squares, the age structure and the deprivation index are read; the resolver passes the buffered region when a buffer is set. |
| `age_countries` | `list[str]` \| `None` | `None` | — | Injected by `resolve_runtime_params`: the countries the acquisition region reaches, which choose WorldPop's files. |
| `fetch_cache_dir` | `str` \| `None` | `None` | — | Injected by the resolver: the shared download store's root, where WorldPop's files are kept. Out of the reuse key. Without it the files are checked in a temporary folder and `derive` downloads them again. |

The season (`urban_heat.season`, `season_start_month`) and the Sentinel-2 catalogue are the
layer loaders' parameters.

Not set by the resolver yet (heat's legacy methods, ADR 0025):

| Field | Type | Default | Semantics |
| ----- | ---- | ------- | --------- |
| `method` | `reviewed` \| `legacy_open` \| `legacy_ee` | `reviewed` | `reviewed` is the published profile; the others run legacy's index (see "Legacy methods"). |
| `window` | `[str, str]` \| `None` | `None` | Injected under a legacy method: `heat_season`'s window. |
| `legacy_scale_m` | `float` \| `None` | `None` | Injected under a legacy method: legacy's grid side, `heat_season`'s. |
| `region_wkt`, `buffered_wkt` | `str` \| `None` | `None` | Injected under a legacy method: the region and the acquisition region (EPSG:4326). |
| `buffer_m` | `float` \| `None` | `None` | Injected under a legacy method: the region's buffer, from the buffered region feature (0 without one). |

## 4. Behavior

On every apply, before the reuse key is composed, the loader resolves its three sources, one
part each (`source_selector`), which the runner pins for the project:

- `grdi`: the deployment's GRDI copy, by its files' SHA-256, or `tagged_digest("grdi_absent",
  year)` when it has none. A pin of no copy stays so when an operator adds one later: the
  project gets it through "Check for source updates". A pinned copy that is gone fails with
  `source_pin_unavailable` ("GRDI v1").
- `lcz`: the zone map, a published Zenodo file that never changes: its address and version name
  it, and nothing is read to resolve it.
- `age_structure/<ISO3>`, one part per country in `age_countries`: that country's WorldPop files
  for the year, downloaded into the shared store (or found kept there) and named by their
  SHA-256. The pin's `content_sha256` is the first age band's SHA-256, a member of the country's
  cached artifact, so `cache_retained_artifacts` keeps the whole artifact out of the cache
  budget; `metadata.replaced_in_place` is true (WorldPop republishes at the same address). A
  pinned country WorldPop now serves other bytes of fails with `source_pin_unavailable`
  ("WorldPop R2025A age structure"); an update check downloads them again. The selector names
  the release, the year, the country and the URL template, so a change of any is a new source
  rather than a failure. With the cache off the files are checked in a temporary folder and
  downloaded again by `derive`.

The season and its scenes are the layers' pins: a new or withdrawn scene, or a season that has
since ended, reaches a layer loader only through the update check, and its rewritten feature
re-keys this one. This loader reads no climate.

The single `derive` step:

1. Read the two layers from their upstreams' features: the file, its bands, the season it was
   built for (`period`), how the season was found, and its scenes.
2. The two layers must carry the same season. They find it each for itself, so they differ only
   when a run crosses midnight UTC on the day after a season ends, between the two; the loader
   then stops (`ValueError`), and the next run agrees.
3. The season is written on the region (`hot_season_start`, `hot_season_end`) and in the lineage
   of every observation.
4. A layer with no scene has no file: its keys are not written (step 13), and with no Sentinel-2
   file the Landsat layers keep every pixel (step 7).
5. The layers' files are theirs to keep: this loader declares only the zone map's clip.
6. Average each layer over the squares of a `scale_m` lattice on multiples of `scale_m` in
   `metric_crs` (the region's own UTM zone), from its valid pixels, each pixel counting by the
   share of it in the square (`ghsci.imagery.zonal`): 40 m and 30 m pixels do not nest in the
   squares, and a layer can be in the next UTM zone.
7. `heat_land_share`: the share of each square's pixels that are land, a cell taking it as it takes
   the layers (step 9). A pixel is land if Sentinel-2 read it clear and not water at least a tenth as
   often as the region's most-seen pixels (the top 5 %, a pass counting once), and only land pixels
   enter step 6.
   Scene masks are not enough: under thin cloud a sea pixel can pass as clear land, and with its
   other scenes masked as water that one reading is its whole season (Tallinn: -24 °C). Landsat's
   count cannot say which pixels are land, because its temperature has fixed gaps over dry land
   (Olomouc: 84 % of pixels, as in legacy). Without a Sentinel-2 scene there is no share, and the
   Landsat layers keep every pixel.
8. `pop_density`: the project's `population_total`, each cell split over the squares by the share
   of its area in each, over the square's area. A cell with no such observation counts 0. Its own
   observations are read, so it follows the project's population source, not a fixed asset.
9. Per project grid cell, the coverage-weighted mean of the squares it touches (exactextract), so a
   cell of any size or lattice takes the 1 km scale. An overlap of under a hundred-thousandth of a
   square does not count (10 m² at 1 km: a strip 1 cm wide along a whole side, or 10 cm wide along a
   100 m cell): it is rounding from the cell's trip through EPSG:4326, up to 1.3 mm in EPSG:5635. So
   a cell wholly on a square with no value has none, where a mean over valid pixels would otherwise
   take the neighbour's whole value from that sliver. A cell with a value keeps it. A real cell under
   about 3 m across on a 1 km square would read as having no value.
   The four satellite layers are also written per cell from the layer's own land pixels, under
   the key with `_cell` after it (`lst_c_cell`, `albedo_cell`, `ndvi_hot_cell`, `ndbi_cell`): the
   coverage-weighted mean of the pixels in the cell, no square in between. These are for the
   maps of the inputs only. The index, its three scores and the city figures read the squares'
   keys, so the published 1 km scale of the method does not move.
10. `lcz_rank`: Demuzere et al.'s global map v3.0.0, the window of its own pixels under the lattice
   read from Zenodo in its own CRS, nothing resampled, and cached (Tier 2) by the lattice. A repair
   (`force_refresh` alone) does not read the map again; `force_redownload` does. Each
   square takes the zone covering most of it by exact coverage, the higher zone in a tie, and the
   zone its rank by the heat it keeps, in legacy's order: 17, 11, 12, 13, 14, 9, 6, 16, 7, 4, 5, 10,
   8, 1, 3, 2, 15, from rank 1 to rank 17 (`ghsci.imagery.lcz`). A rank has no mean, so a cell takes
   the rank covering most of it, the higher rank in a tie, from the squares that have one, by the
   rule of step 9, so a cell wholly on a square with no rank has none.
11. `popv_pct` and `cdr`: WorldPop R2025A age structure, 1 km, constrained, both sexes, for `year`
    or 2030 if later. It has no HTTP Range, so each country the acquisition region reaches
    (`countries_reaching`) is downloaded whole, once per deployment (Tier 1): twenty files, one per
    age band. A repair (`force_refresh` alone) does not download them again; `force_redownload`
    does, as for an image block. A country WorldPop has no file for (404) is left out and named in `details_json`. The
    windows are mosaicked on WorldPop's pixels without resampling, no value meaning no people,
    and summed into four groups: under 5, 5 to 14, 15 to 64, 65 and over. A cell takes the
    coverage-weighted mean of each group from WorldPop's pixels directly, not from the squares, and
    `popv_pct` is 100 × (under 5 + 65 and over) / everyone, and `cdr` 100 × under 15 / 15 to 64.
    Both are therefore ratios of people, and a cell with nobody has neither.
12. `shdi` and `imr`: GRDI v1's two components, from `<storage.reference_dir>/grdi`, where an
    operator copies them once ([`DEPLOY.md`](../../../DEPLOY.md)): NASA serves them behind a login,
    so a run does not fetch them. Each file's sha256 is checked. A cell takes the coverage-weighted
    mean of GRDI's own pixels, from its valid ones. Without both files, or outside GRDI's extent,
    neither key is written and `details_json` names what is missing.
13. Write the observations (a cell with no valid square gets `quality_flag="null"`). A key with no
    value in any cell is not written, and what an earlier run wrote for it is retired
    (`retired_observation_scopes`): these rows sit on features other loaders keep, so nothing else
    would.
    `details_json`: the season and how it was found, each layer's scene ids and how many
    gave a clear pixel (all four copied from the layers' features), the metric CRS, the scale, the size of the Sentinel-2 pixels read
    (`sentinel2_resolution_m`), the zone map's version and cache outcome,
    WorldPop's release, year and countries, GRDI's version and missing files, and `keys_written`.

Each method retires the keys it does not write, the other method's included: `reviewed`
retires legacy's five results, a legacy method the own-pixel keys.

### Legacy methods

Under `legacy_open` or `legacy_ee` (not selectable before the release) the loader reads
`heat_season` (its optional upstream; without it, or without `metric_crs`,
`resolve_runtime_params` raises `ValueError` naming it) and runs legacy's index on
legacy's two grids (`ghsci.imagery.legacy_grid`) at `heat_season`'s scale:

- the four satellite layers from the composites' `cells.tif` and `lattice.tif`; a
  composite built for another season or other grids is refused (`ValueError` naming it);
- population density by legacy's recipe (`legacy:1491`) on the raster `raster_grid` read
  in this apply (its resolved `source_path`; `ValueError` without one): read at each cell
  as Earth Engine reads a raster (`ee_emulation.file_at`), each pixel's people over its
  area in km². The raster's digest enters the reuse key as `population_sha256`;
- the climate zone rank, the vulnerable share, the child dependency ratio, SHDI, IMR and
  each cell's land share from `ghsci.imagery.heat_inputs`: under `legacy_open` Zenodo's
  zone map, WorldPop R2025A, the operator's GRDI copy and OpenStreetMap's water polygons;
  the two age figures by legacy's recipe (`legacy:1503-1650`): each age band and the
  release's total population read at the cell as Earth Engine reads them, then the share
  under 5 or 65 and over of the total, and the children over the working ages, each over
  the total; no figure where the total is 0, nor where a figure is exactly 0;
  under `legacy_ee` legacy's Earth Engine recipes (`RUB/RUBCLIM/LCZ`, `WorldPop/GP/100m`,
  the `GUHVI` SHDI, IMR and coastline assets), whose ranges (all inputs but population)
  come from Earth Engine in one request;
- `legacy_heat_index.index` turns them into scores, the three sub-indices, the index and
  its quintile classes. A project cell takes the coverage-weighted mean of the legacy
  cells it touches; the class and the zone rank the one covering most of it.

It writes the inputs under `reviewed`'s keys (no own-pixel keys) and legacy's results as
`legacy_exposure_index`, `legacy_sensitivity_index`, `legacy_adaptive_capability_index`,
`legacy_guhvi` and `legacy_guhvi_class`. Without the dependency ratio, SHDI or IMR (no WorldPop, no GRDI copy) there is no adaptive
capability, index or class (legacy always has all three): those keys are retired and
`details_json.no_index` names what is missing. Composites built under another method
than the index's are refused, as are those of another season or grid.
`details_json` also holds the method, CRS, scale, window, the inputs read, the
composites' scene ids per collection, the ranges, the quintiles and
`not_checked_against_legacy` (why the run is outside what was measured against legacy,
or `null`).

Pins: every part's selector holds the method and scale (`urban_heat_*_legacy_v1`). Under
`legacy_open`: `grdi`, `lcz`, `age_structure/<ISO3>` as under `reviewed`, and `water`
(the kept download's day and SHA-256). Under `legacy_ee`: `heat_assets` (the assets'
`updateTime`), `lcz` and `age_structure` (the image ids over the buffer's bounds). A
pinned part reads nothing when resolved; `derive` checks it is still served and fails
with `SourcePinUnavailable` naming the dataset when it is not.

## 5. Validation & expectations

`UrbanHeatExpectations.expected_min_observations = 0`: a layer with no scene, a region no
WorldPop country reaches, or a deployment without its GRDI copy writes none of those keys, and the
indicators that need them are not scheduled.

## 6. Error conditions

- The region refs are absent from the upstream region loader's results (`ValueError` from
  `_upstreams.region_feature`).
- An upstream does not carry exactly one layer feature, or the two layers carry different
  seasons (`ValueError`).
- A read of the zone map fails after its retries (`rasterio.errors.RasterioIOError`), or a WorldPop
  download fails with anything but a 404 (`DownloadHTTPError`), or returns something that is not a
  WGS84 GeoTIFF (`ValueError`).
- A file in the GRDI copy is not GRDI v1's: its sha256 differs (`ValueError`).
- `metric_crs` is not metric or does not cover the region (`resolve_metric_crs`).

## 7. Status & roadmap

| Capability | Status |
| ---------- | ------ |
| Season, Landsat LST and albedo, Sentinel-2 NDVI and NDBI, population density | Shipped |
| LCZ rank, share aged under 5 or 65 and over, child dependency ratio, SHDI, IMR | Shipped |
| GUHVI indicators and the Settings page | Shipped |
| `legacy_ee` profile, the MODIS season, TOA albedo | Planned (PR 8b) |
| USGS M2M fallback for scenes Planetary Computer lacks | Planned (PR 8b, with its client) |
| Block-wise composites for metropolitan regions | Planned, if memory requires |

## 8. References

- [ADR 0019](../../../adr/0019-green-space-and-urban-heat-from-open-imagery.md)
- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- Liang (2001), *Remote Sensing of Environment* 76:213; Smith (2010), *Landsat 7 albedo* note
- Karger et al. (2017), *Scientific Data* 4:170122 (CHELSA)
- Demuzere et al. (2022), *Earth System Science Data* 14:3835, [zenodo.8419340](https://doi.org/10.5281/zenodo.8419340)
- WorldPop, [10.5258/SOTON/WP00842](https://doi.org/10.5258/SOTON/WP00842) (age structure)
- CIESIN, Columbia University (2022), *Global Gridded Relative Deprivation Index (GRDI), Version 1*,
  NASA SEDAC, [10.7927/3xxe-ap97](https://doi.org/10.7927/3xxe-ap97)
- Global Data Lab, [Subnational Human Development Index](https://globaldatalab.org/shdi/), v4.0
