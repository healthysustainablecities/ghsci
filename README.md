# Global Healthy and Sustainable City Indicators (GHSCI)

An open-source tool for measuring, monitoring and reporting on policy and spatial urban indicators for healthy, sustainable cities worldwide using open or custom data.  Designed to support participation in the [Global Observatory of Healthy and Sustainable Cities](https://healthysustainablecities.org)' [1000 city challenge](https://www.healthysustainablecities.org/1000cities).  

This software can be configured to support comparisons within- and between-cities and across time, benchmarking, analysis and monitoring of local policies, tracking progress, and inform interventions towards achieving healthy, equitable and sustainable cities.  It also support generating resources including maps, figures and reports in multiple languages, so these can be made accessible for use by local communities and stakeholders as a source of evidence to advocate for change.

This repository is for a rebuild of the software commencing in 2025, according to plans outlined here:
https://github.com/healthysustainablecities/ghsci-software-planning

Miro board sketch pad is here: https://miro.com/app/board/uXjVIkLYfCg=/?share_link_id=42390876726

## Quickstart: Loading Spatial Data with fetch_data

The `fetch_data` function provides a simple, flexible API for loading spatial data from a variety of sources. It supports minimal, path-based, keyword-argument, and advanced config usage patterns.

### Minimal usage (auto-detects everything):
```python
gdf = fetch_data("data/monaco.geojson")
```

### Path keyword argument:
```python
gdf = fetch_data(path="data/monaco.geojson")
```

### Specify backend or resultset:
```python
tbl = fetch_data("data/monaco.geojson", resultset="geoarrow")
gdf = fetch_data("data/monaco.geojson", backend="geojson", resultset="geopandas")
```

### Filtering options:
```python
# Filter at the backend (e.g., SQL WHERE, API query)
gdf = fetch_data("data/monaco.geojson", preprocessing_filter="population > 1000")

# Filter after loading (e.g., pandas/GeoPandas query)
gdf = fetch_data("data/monaco.geojson", postprocessing_filter="area > 10 and type == 'A'")
```

### Advanced usage (full config):
```python
gdf = fetch_data({
    "source": {"type": "vector"},
    "backend": {"type": "geojson", "path": "data/monaco.geojson"},
    "resultset": "geopandas"
})
```

> **Note:** Internally, DataSource and Backend now only use `options` (not the full config dict). All configuration must be provided via the appropriate sub-dictionaries (e.g., `source`, `backend`). This improves consistency and maintainability.

### Passing extra options to the backend:
```python
gdf = fetch_data("data/monaco.geojson", foo="bar")  # 'foo' will be passed to backend config
```

See the function docstring for more details and advanced options.
