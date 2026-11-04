"""Comments for the YAML export of a project config — the ONE place to edit them.

The "download / edit config as YAML" surface renders a config annotated with short
guidance comments. Those comments live here (not in the model docstrings, which
document the API/schema and are deliberately fuller). To add or change a comment,
edit ``CONFIG_YAML_COMMENTS`` below — nothing else.

Keys are **dotted config paths**; values are **short one-liners** (kept terse on
purpose — the goal is a readable file, not a manual). Only fields worth a note get
an entry; everything else stays comment-free. Examples of paths:

    "name"                      -> the top-level ``name`` field
    "region"                    -> the ``region`` section
    "region.bbox"               -> ``bbox`` inside ``region`` (any region kind)
    "sources.population.preset" -> nested under ``sources`` -> ``population``

The annotator (``settings.serialization.project_config_to_annotated_yaml``) also
puts a blank line before every top-level section for readability — that spacing is
automatic and needs no entry here.
"""

from __future__ import annotations

CONFIG_YAML_COMMENTS: dict[str, str] = {
    # --- Identity -----------------------------------------------------------
    "name": "Human-readable project name.",
    "codename": "Project id (lowercase letters, digits, underscores or hyphens).",
    "description": "Optional free-text description.",
    # --- Region -------------------------------------------------------------
    "region": "Study area. Set 'kind', then the matching field below.",
    "region.kind": "How the area is given: bounds / place / wkt / geojson / file.",
    "region.bbox": "kind=bounds: [min_lon, min_lat, max_lon, max_lat] in EPSG:4326.",
    "region.query": "kind=place: a geocodable place name, e.g. 'Las Palmas, Spain'.",
    "region.country_code": "kind=place: ISO 3166-1 alpha-2 bias for the geocoder.",
    "region.wkt": "kind=wkt: a WKT polygon.",
    "region.crs": "kind=wkt: CRS of the WKT (default EPSG:4326).",
    "region.geojson": "kind=geojson: an inline GeoJSON geometry/feature (EPSG:4326).",
    "region.original_filename": "The file you uploaded.",
    "region.path": "Internal storage reference (auto-managed — see original_filename).",
    "region.buffer_m": "Edge-effect buffer for data acquisition (metres; 0 = none, 1600 = legacy).",
    "metric_crs": "Projected CRS for the legacy grid, buffer and network; null = local UTM.",
    "default_source_crs": "Fallback CRS for source files that declare none.",
    # --- Scope --------------------------------------------------------------
    "target_year": "Analysis target year.",
    "country": "ISO 3166-1 alpha-2 country.",
    # --- Sources ------------------------------------------------------------
    "sources": "Input datasets (population + OSM are required).",
    "sources.population": "Population grid (required).",
    "sources.population.loader": "Loader id, e.g. raster_grid_loader.",
    "sources.population.preset": "Catalog preset id (GET /catalog/presets), or null for a custom file.",
    "sources.population.params": "Loader parameters (preset-specific).",
    "sources.population.params.source_path": "Server-side path to a custom population raster (advanced; otherwise use 'preset').",
    "sources.osm": "OpenStreetMap (required) — powers network / POIs / open space / transit access.",
    "sources.osm.params.osm_extract_source": (
        "Where to fetch the OSM extract: Geofabrik / BBBike / OSMfr / any."
    ),
    "sources.osm.params.source_path": "Internal storage reference (auto-managed).",
    "sources.osm.metadata": "Provenance for the OSM source.",
    "sources.osm.metadata.short_name": "The .pbf file you uploaded.",
    "sources.gtfs": "Optional GTFS transit feeds (list; empty = none).",
    "sources.custom_data": "Optional custom datasets (list).",
    # --- Accessibility pipeline (typed sections; were sources.*_overrides) ---
    "sample_points": "Pedestrian walkability sampling (interval_m, clip_to_grid_cells).",
    "access_scores": "Access-score method for every access indicator; per-slug overrides win.",
    "access_scores.scoring": "binary = published GHSCI 0/1 at 500 m; soft_threshold = Higgs 2019 sigmoid.",
    "poi": "Per-project POI (destination) taxonomy overlays.",
    "open_space": "Open-space area filter (the definition is fixed-legacy; only the threshold is configurable).",
    "green_space": "Green space from Sentinel-2 imagery (off by default; no imagery is fetched unless enabled).",
    "custom_areas": "Your own polygons (school districts, suburbs), reported area by area; unset = none.",
    "urban_heat": "Urban heat from satellite imagery (off by default; no imagery is fetched unless enabled).",
    "aggregation": "Analysis grid results report on; default = legacy GHSCI's 100 m grid.",
    "population": "Population value knobs (round_value + the map display threshold).",
    # --- Per-indicator method/parameter config (separate from loader sections) -
    "indicators": "Per-indicator method/parameter config (overrides + disabled).",
    "indicators.overrides": "Per-slug param overrides {slug: {param: value}}; published defaults if omitted.",
    "indicators.disabled": "Indicator slugs to skip computing (one unified set; no legacy variants).",
    # --- Street network -----------------------------------------------------
    "street_network": (
        "How the routable street network is built from OSM "
        "(travel-mode profile and topology tuning)."
    ),
    "street_network.profile": (
        "Travel mode: ghsci_pedestrian (published filter; default) / walking "
        "/ cycling / driving."
    ),
    "street_network.intersection_count_tolerance_m": (
        "Merge radius in m: nodes within 2x this count as one (12 = published); "
        "null = degree>=3."
    ),
    # --- Methodology --------------------------------------------------------
    "methodology": (
        "Science version: legacy_v4_16 (default, legacy GHSCI) / legacy_v0 / v1 (reviewed)."
    ),
    # --- Documentation ------------------------------------------------------
    "documentation": "Authorship / contact metadata (optional).",
    "reporting": "Reports to render (default: spatial, English) and the project's own report text.",
    "reporting.languages": "Report languages by tag (en, es, ca, pt, ...), each with the project's text.",
    "reporting.boundary_layers": "Optional boundaries drawn on the report's study-region map (context only).",
}
