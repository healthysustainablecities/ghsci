# Bundled data

The code is MIT-licensed (`LICENSE`). The data files bundled with it are not the
project's own work and keep their sources' terms. They are the worked example
and the test fixtures; the app credits each source it computes from at run time
(`src/ghsci/catalog/attribution.py`).

| Files | Source | Terms |
|---|---|---|
| `src/ghsci/loaders/data/las_palmas*_osm_*.pbf` | © OpenStreetMap contributors, via legacy GHSCI's worked examples | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) |
| `src/ghsci/loaders/data/las_palmas*_ghs_pop_*.tif`, `*urban_centre*.gpkg` | European Commission JRC, GHSL (GHS-POP, GHS-UCDB) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| `src/ghsci/loaders/data/las_palmas*_gtfs_guaguas*.zip` | Guaguas Municipales, Las Palmas de Gran Canaria | No licence stated; published for public reuse with credit to Guaguas |
| `src/ghsci/loaders/data/country_boundaries_ne_10m.parquet` | Natural Earth | Public domain |
| `src/ghsci/loaders/data/las_palmas_region_boundary.geojson`, `las_palmas_report_*.jpg` | Legacy GHSCI (`global-indicators`) worked example | MIT |
| `tests/fixtures/legacy_ee/`, `tests/fixtures/legacy_heat_imagery.npz` | Legacy GHSCI outputs, computed on Google Earth Engine from Landsat 8 and Sentinel-2 imagery and OpenStreetMap | Imagery: USGS (public domain), Copernicus Sentinel data; OSM-derived parts: ODbL 1.0 |

Provenance and checksums of the worked example's files: `src/ghsci/bundled_data.py`.
