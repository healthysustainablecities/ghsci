# M8 — Legacy Audit: OSM Ingestion + POIs / Network / Open Spaces

Per CLAUDE.md "Per-milestone legacy audit" rule. M8 ships:
- `OsmLoader` — multi-step external loader (PBF → Standardized GeoParquet via QuackOSM).
- `PoiLoader`, `NetworkLoader`, `OpenSpaceLoader` — downstream derivations from the Standardized OSM data.

**Reference repo:** https://github.com/healthysustainablecities/global-indicators (legacy v0).

This is a **concept inventory**, not a file-by-file copy. The v2 architecture lands the same WHO-aligned destination semantics through a different pipeline (DuckDB + QuackOSM + iD presets).

## Sourcing & configuration

**Acquisition.** Legacy does NOT auto-fetch PBFs. Operator pre-positions a PBF under `process/data/OpenStreetMap/<folder>/`; the region YAML references it via `OpenStreetMap.data_dir`. Per-region YAML also carries `publication_date` (yyyymmdd), `source`, `licence`, `note` — purely metadata.

**Per-region OSM yaml block** (`process/configuration/regions/example_ES_Las_Palmas_2023.yml:179-192`):
```yaml
OpenStreetMap:
  data_dir: OpenStreetMap/Example/example_las_palmas_2023_osm_20230221.pbf
  source: OpenStreetMap.fr
  publication_date: 20230221
  licence: ODbL
```

**Pre-processing** (`process/subprocesses/_02_create_osm_resources.py:42-85`): study-region poly file extraction via `osmconvert`, then `osm2pgsql` import to PostGIS with hstore tags, then `ST_Transform(way, {srid})` to project metric CRS.

**Network config** (`process/configuration/templates/config.yml`): `network.pedestrian` (Overpass query), `osmnx_retain_all`, `polygon_iteration`, `connection_threshold`, `intersection_tolerance`.

**Destinations config**: `points_of_interest.destination_list` (operator-curated list of dest_name labels) + `osm_destination_definitions` (CSV path, default `process/configuration/osm_destination_definitions.csv`).

## Destination definitions

**Schema** (`osm_destination_definitions.csv`, 57 rows / 17 distinct dest_name categories):
`dest_name, dest_full_name, detail_name, detail_name_full, key, value, global_freq_2018_nov, pre-condition, description, domain, note`.

**17 destination categories** with WHO-aligned grouping:
- **Food / groceries**: `fresh_food_market` (bakery, butcher, supermarket, greengrocer, market, deli, cheese), `convenience`.
- **Food / dining**: `restaurant`, `cafe`, `fast_food`, `food_court`, `pub`, `bar`.
- **Healthcare**: `hospital`, `aged_care`.
- **Education**: `school`, `university`, `childcare`, `youth_centre`.
- **Community**: `library`, `community_centre`.
- **Public transport**: `pt_any` (9 OSM tag combinations: `public_transport=platform/stop_position/station`, `highway=bus_stop/platform`, `railway=platform/tram_stop/stop`, `amenity=ferry_terminal`).

**Tag-filter logic** (`process/subprocesses/_05_compile_destinations.py:86-137`):
- Single tag (default): `key=value` SQL equality.
- Conjunction: rows with `pre-condition=AND` require multiple keys to coexist.
- Disjunction: multiple rows for same `dest_name` are OR'd at compile time.
- Negation: `pre-condition=NOT` translates to `key!=value OR key IS NULL`.
- Presence-only: `value='NULL'` translates to `key IS NOT NULL`.

No regex; pure equality / inequality. Both point + polygon geometries are extracted; polygons centroided to points (`_05_compile_destinations.py:155`).

## Open spaces

**`process/configuration/osm_open_space.yml`** — 88 SQL fragments parameterizing the open-space pipeline.

**Inclusion**: explicit `leisure IS NOT NULL`, `beach IS NOT NULL`, `place='square'`, `highway='pedestrian'`, plus 19 `landuse` values (park, recreation_ground, garden, forest, common, sport, etc.) and 7 `boundary` values (national_park, nature_reserve, regional_park, etc.).

**Water exclusion** (`os_water`): natural/landuse/leisure tags matching atoll, lake, marsh, river, wetland, swimming_pool — flagged but excluded from public-open-space size calculations.

**Exclusions** (`os_excluded_keys`, `os_excluded_values`): military / agricultural / forestry land uses; access tags (employee, no, private, staff); 30+ `sport=*` exclusions (archery, golf, motocross, polo); 25+ `amenity` exclusions (school, university, carpark, hospital, cemetery).

**Morphological filter** (`linear_feature_criteria`): area > 0.5 ha AND roundness < 0.25 → flagged as linear (likely riverbank, not park). Linear features kept only if (a) > 20% area overlap with non-linear OS, (b) > 50 m conjoint boundary with non-linear OS, or (c) min-bounding-circle diameter < 800 m.

**Clustering**: `ST_ClusterWithin` at 0.001° tolerance to merge spatially proximate OSM features into single open-space records. Public-access boolean cascades nested logic (within_public, within non-public area).

## Street network

**Library**: OSMnx 2.0.* (per `docker/environment.yml:6`) + pgRouting topology setup.

**Pedestrian filter** (Overpass query template):
```
["highway"]["area"!~"yes"]["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]["foot"!~"no"]["service"!~"private"]["access"!~"private"]
```

**Build pipeline** (`_03_create_network_resources.py:108-136`):
1. `ox.graph_from_polygon(..., network_type='walk', custom_filter=pedestrian)`.
2. To-undirected (drops directional artifacts).
3. `ox.consolidate_intersections(tolerance=intersection_tolerance)` — default ~200 m, region-configurable.
4. Multi-polygon: iterate per polygon (islands), `nx.compose()` to merge.
5. Optional `connection_threshold`: drop network islands smaller than N meters.

**Edge attributes**: `length`, `osmid`, `geometry` (LineString in project CRS after `ST_Transform`). pgRouting topology adds source/target node IDs for routing.

**CRS flow**: OSMnx fetches in EPSG:4326; stored as `geom_4326`; transformed to project CRS for analysis.

## POIs end-to-end pipeline

**Geometry** (`_05_compile_destinations.py:40-195`):
- Nodes (Points) inserted directly.
- Ways/relations (Polygons) → `ST_Centroid` to Points.
- **No de-duplication** when an amenity is tagged on both a node and a containing way; both rows survive as separate POI centroids.

**Pipeline**:
1. Create empty destinations table (`dest_oid SERIAL PK, osm_id, dest_name, dest_name_full, geom POINT`).
2. For each `dest_name` group: build WHERE clause from AND/OR/NOT pre-conditions; INSERT from `osm_point` and from `osm_polygon` (centroided).
3. GIST spatial index.
4. Optional: merge custom_destinations (operator CSV with name, lon, lat, epsg).

**Validation**: NONE — zero-POI categories silently insert with count=0.

## Public transport (combined OSM + GTFS)

**OSM PT tags**: `pt_any` destination already enumerated above.

**GTFS** (`process/configuration/regions/example_*.yml:296-338`): optional `gtfs_feeds` block per region. Separate script `_10_gtfs_analysis.py`:
- Stop-level: GTFS stops.txt intersected with AOI bbox.
- Service interval: calendar.txt + stop_times.txt → trip counts per day.
- Date range: operator-configurable representative weekday.
- Optional `interpolate_stop_times` for missing departure times.

**No explicit OSM↔GTFS merge** in M8 scope; combination happens at indicator-compute time.

## Robustness

**CRS**: OSM ingested in EPSG:4326, immediately transformed to project metric CRS via `ST_Transform(way, {srid})`. All distance calculations in metric CRS.

**Validation gaps**:
- **NO PBF coverage check** — partial-coverage PBFs ingest silently.
- **NO zero-POI gate** — categories with no OSM matches insert with count=0.
- **NO empty-network gate** — empty network proceeds; downstream errors.
- Sanity stats published only AFTER all analysis (preliminary validation report); NOT enforced as ingestion gates.

**Edge cases**:
- Antimeridian: acknowledged unhandled (`ogr2poly.py` comment).
- Water-only AOI: zero-POI / empty-network silent.
- Sparse coverage (Global South): no fallback for locale-specific tag keys.

## What v2 M8 must carry

Cite legacy `file:line` for each.

1. **17 destination categories + WHO-aligned grouping** — `process/configuration/osm_destination_definitions.csv`. Migrate intact as the seed for the WHO-overlay layer (Layer 2 on top of iD presets).

2. **57 key-value tag rules with AND/OR/NOT/presence semantics** — same CSV. Translate to YAML/Pydantic with explicit operators; preserve every semantic.

3. **88 open-space SQL criteria** — `process/configuration/osm_open_space.yml`. Translate to DuckDB-spatial SQL templates or declarative loader rules. Carry: inclusion lists, exclusion lists (military/private/sport-specific), water exclusion, linear-feature filter, clustering tolerance, public-access cascade.

4. **Pedestrian Overpass filter string** — `network.pedestrian` YAML; pass to OSMnx as `custom_filter`.

5. **OSMnx settings**: `osmnx_retain_all`, `polygon_iteration`, `connection_threshold` (m), `intersection_tolerance` (m, default 200), `consolidate_intersections` step.

6. **CRS reprojection flow**: standardize keeps source CRS (EPSG:4326 from QuackOSM); reprojection to project metric CRS at the to_curated step (matches `19_POPULATION_VERTICAL_SLICE.md` claim 11 / M7 invariant).

7. **Geometry centroiding**: nodes as-is; ways/relations → centroid (ST_Centroid for DuckDB / shapely.centroid for Python loaders).

8. **PT tag set**: 9 OSM combinations for `pt_any`. Reused by future TransitLoader.

9. **Operator-extensibility**: custom destinations (CSV with name, lon, lat, epsg) — preserve as `ProjectConfig.sources.osm.custom_destinations`.

## What v2 M8 must replace

1. **`osm2pgsql` + PostGIS ingestion** → **QuackOSM (DuckDB-spatial-native) → Standardized GeoParquet**. Single typed table with node/way/relation geometry types instead of legacy's split point/line/polygon tables.

2. **PostGIS SQL** for open-space clustering (1000+ lines of `ST_ClusterWithin`, `ST_Difference`, `ST_Union`) → **DuckDB-spatial SQL** or shapely/geopandas Python in a loader.

3. **`osmconvert` poly-file extract** → **QuackOSM bbox/polygon filter** (native, multi-threaded).

4. **pgRouting topology setup** → **OSMnx in-memory graph + NetworkLoader serialization** (pickle/GraphML). pgRouting is out-of-scope for v1.

5. **Hardcoded `points_of_interest.destination_list`** → **`openstreetmap/id-tagging-schema` ISC presets as Layer 1** with the legacy CSV semantics overlaid as Layer 2 (WHO-aligned destinations). Operators extend Layer 2 via project config; never edit Layer 1 vendored upstream.

6. **CSV `pre-condition` column with text logic** (AND/OR/NOT scattered in a single field) → **explicit Pydantic IDL** with operators as first-class union variants.

7. **Operator-supplied PBF only** → **two-mode `OsmLoader.fetch_raw`**: operator path AND auto-fetch (Geofabrik smallest-region selection via QuackOSM's auto-region API, with content-addressing + MD5 verify against the source).

8. **Silent partial-coverage** → **expectations gate** (`expected_min_pois_per_category`, optional bbox-coverage check) raising `ExpectationSuiteFailed` with structured `error_code` per the M7 pattern.

## Integration sketch for v2 M8

The audit is a contract; the plan doc (`M8_PLAN.md`) splits the work into slices.

- **Fetch step**: operator `source_path` OR auto-fetch via QuackOSM auto-region from project AOI.
- **Standardize step**: QuackOSM PBF → Standardized GeoParquet (nodes / ways / relations + tags). Per-region snapshot URL + MD5 captured in `metadata_json`. Raster-style M7 idempotency: `source_fingerprint` over the PBF sha256.
- **PoiLoader (downstream of OsmLoader)**: vendored `id-tagging-schema` JSON + WHO-aligned overlay rules (seeded from legacy CSV) → curated POI features with `attribute_key` per WHO destination type.
- **NetworkLoader (downstream of OsmLoader)**: OSMnx-driven graph extraction with the pedestrian filter, intersection consolidation, optional connection-threshold pruning.
- **OpenSpaceLoader (downstream of OsmLoader)**: port the 88 SQL fragments into DuckDB-spatial against the Standardized PBF.

Distinctly v2 improvements:
- DuckDB throughout — no PostGIS dependency.
- Multi-derivation from single ingest (matches the user's "ingest-once / derive-many" instinct).
- QuackOSM auto-fetch closes the operator workflow gap city2graph leaves open.
- iD presets give a maintained OSM-native taxonomy baseline; legacy CSV becomes a thin overlay rather than the whole truth.
