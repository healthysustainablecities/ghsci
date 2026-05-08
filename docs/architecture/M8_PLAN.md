# M8 — OSM Ingestion + POIs / Network / Open Spaces

**Goal.** Ship the OSM data family: a single multi-step `OsmLoader` that lands raw PBF in Standardized GeoParquet, plus three downstream loaders (`PoiLoader`, `NetworkLoader`, `OpenSpaceLoader`) that derive curated features from the Standardized data. Closes the operator workflow gap city2graph leaves open: AOI in, ingested out — operator can supply a PBF or let M8 fetch the smallest containing Geofabrik extract.

**Inputs.**
- Concept inventory: `M8_LEGACY_AUDIT.md`.
- Architecture contracts: `05_DATA_PIPELINE.md` (Standardized contract, the "exactly one reprojection step" invariant), `12_ORCHESTRATION.md` (loader DAG topology), `M7_PLAN.md` + M7 review-loop fixes (the loader contract pattern this plan follows).
- Library research: QuackOSM 0.17.1 (DuckDB-native PBF→GeoParquet, AOI auto-region, multithreaded), `openstreetmap/id-tagging-schema` (ISC, ~1,000+ presets, weekly updates), OSMnx 2.x (already pinned).

**Out of scope for M8.**
- pgRouting topology setup (legacy uses it for routing; v1 keeps OSMnx in-memory graphs).
- GTFS feed ingestion (separate M9 GtfsLoader).
- Combined OSM↔GTFS public-transport stop reconciliation (indicator-compute concern).
- Overture Maps / Foursquare POI taxonomies as dependencies (optional enrichment in M8.x).
- Density / accessibility indicator implementations (those land in M9+ alongside the AccessibilityLoader).

## Two-layer POI taxonomy

Industry-aligned design (Pelias categories, OpenPOIService `categories.yml`, OpenMapTiles `class.sql` + Mapbox Streets `class` over `maki`, Tilezen `kind` over iD presets). Validated by external research before slice 3 implementation.

**Layer 1 — vendored, version-pinned OSM-native baseline.** Pin `openstreetmap/id-tagging-schema` (ISC license; the de-facto OSM-native preset library used by iD, Rapid, Vespucci, StreetComplete). **Vendored** under `data/taxonomies/id_presets/<release>/` — NOT fetched at runtime. Schedule the *update* (PR-based release bumps); never the *load*. Record the preset version on every `indicator_result` row so two cities computed under different preset releases are visibly distinguishable. (Rapid fetches at runtime because it's an editor; StreetComplete vendors because it needs research-grade reproducibility — we follow StreetComplete.)

**Layer 2 — WHO-aligned destination overlay.** Pydantic-validated YAML rules (groceries, schools, healthcare, parks, public transport) seeded from the legacy `osm_destination_definitions.csv`. Selects over Layer 1 presets and raw tag predicates with declarative operators:

- `AND` (multiple keys must coexist)
- `OR` (multiple rules per category union)
- `NOT` (exclude `access=private`)
- `key IS NOT NULL` (presence-only)
- `key IN [list]` (value enumeration)
- `key MATCHES /regex/` (small escape hatch for stable regex needs)

**No Lua / Python scripting hook.** Lua filters (Tilemaker, osm2pgsql flex, PgOSM Flex) are right for tile generators where the job is bulk transformation; declarative rules are right for indicator pipelines where reproducibility / audit-diffability / Pydantic validation matter. Pelias, OpenPOIService, OpenMapTiles, Mapbox all chose declarative for the same reason.

**Per-category dedup config.** A POI tagged on both a node and its containing way is a real OSM convention. Layer 2 schema includes per-category `dedup_distance_m` (default per-category) and `prefer: polygon | node | either` (default `polygon` — carries footprint metadata). The loader records `_source_element_count` on each curated POI so a downstream auditor can see the merge happened. WHO-comparability requires this be deterministic and per-category — different cities have different node-vs-polygon tagging conventions (W. Europe tends polygon-rich; Global South tends node-rich); a naive union biases counts upward.

**Operator extension via CSV + YAML overlay.**
- `ProjectConfig.sources.osm.custom_destinations` — CSV of (name, lat, lon, category, epsg) for city-specific POIs the operator wants to inject.
- `ProjectConfig.sources.osm.layer2_overlay` — YAML rules that EXTEND Layer 2 with city-specific tagging conventions (e.g. "in Bogotá, `amenity=marketplace` + `marketplace:type=informal` counts as `groceries`"). Mirrors OpenPOIService's `categories_docker.yml` override pattern. Operators NEVER edit the vendored Layer 1.

**Per-POI quality flags.** Each curated POI carries `quality_flags`: `has_name`, `has_address`, `source_element_type` (node | way | relation), `name_languages` (list of `name:*` keys present). This is the WHO-comparability knob — operators filter on quality when comparing cities with uneven OSM tagging maturity.

**Multi-language + address handling (v1 minimum).**
- Multi-language `name`: store `name`, `name:en`, `name:local` separately (preserve language tags rather than collapsing to one). Indicator math doesn't read names; reports do.
- `addr:*` flattened to a single `address` struct on the curated row.

**Deferred to v1.x (documented):**
- `opening_hours` parsing (non-trivial DSL; none of the 25 v1 indicators read it).
- Wikipedia / Wikidata link resolution (network dependency; defer to enrichment).
- Overture Maps Places + Foursquare Open Source Places as ENRICHMENT sources via separate loaders (`OvertureLoader`, `FoursquareLoader`) feeding the same curated POI table with a `source` column. License heterogeneity (Overture: CDLA-Permissive 2.0; OSM: ODbL; FSQ OS: Apache-2.0) means don't couple them to v1 PoiLoader.

## Two-mode fetch

**Mode A — operator-supplied PBF** (M7 parity). `params.source_path` points at a local PBF; `fetch_raw` copies to `raw_dir`, sha256-fingerprints, returns RawAsset. Mirrors `GhsPopLoader.fetch_raw` exactly.

**Mode B — AOI auto-fetch.** `params.source_path` is None; the loader reads the project AOI (from upstream `RegionLoader` result), calls QuackOSM's auto-region API to identify the smallest containing Geofabrik region, downloads the PBF over HTTPS with MD5 verification against the upstream `.md5` file, stages under `raw_dir/<sha256_prefix>/<region-snapshot>.osm.pbf`. Source URL + upstream MD5 + capture timestamp captured in `metadata_json`.

Reproducibility: every ingestion_run captures URL + upstream MD5 + sha256 of the bytes-as-stored. Re-apply with the same AOI + same upstream snapshot reuses the prior succeeded ingestion_run via the existing M6 deterministic-key contract.

## Slice plan

Each slice ships with tier 1+2+3 tests in the same PR per `15_TESTING.md`. Tier 4+5 land at slice boundaries.

### Slice 1 — Toolchain + `OsmLoader` Mode A (operator-supplied PBF)

**Scope:** wire QuackOSM; ship the loader's standardize step against an operator-supplied PBF. NO POI / network / open-space derivations yet — slice 1 only proves the PBF→GeoParquet path.

- Add `quackosm>=0.17` to `pyproject.toml`.
- Create `src/ghsci/loaders/builtins/osm.py` with `OsmLoader`, `OsmLoaderParams`, `OsmExpectations`.
- `OsmLoaderParams`: `source_path: str | None`, `expected_source_crs: str | None = "EPSG:4326"` (OSM canonical), `tag_filter: dict[str, list[str]] | None = None` (passes through to QuackOSM for early filtering when the AOI doesn't need everything).
- `fetch_raw`: operator path only. Stream sha256 + copy to `raw_dir`, mirroring M7's chunked-write pattern.
- `standardize`: invoke QuackOSM `convert_pbf_to_parquet` with the AOI bbox from `ctx.upstreams['region']` (clip on standardize, not on ingest). Record source CRS + tile count + record count in `metadata_json`.
- `to_curated`: empty batch (slice 1 only stages, doesn't derive). Returns `CuratedWriteBatch()`.
- Expectations: `expected_source_crs` (defaults to `EPSG:4326`); `expected_min_records` for the parquet output.

**Acceptance:**
- Tier 2 unit: synthetic small PBF (~Monaco-scale) → standardize produces a valid GeoParquet readable by DuckDB-spatial; metadata captures source-format + record count.
- Tier 3 contract: parameterized [memory, duckdb] backends; `OsmLoader` ingests the fixture against both backends end-to-end.
- Tier 5 e2e: extends `tests/e2e/test_population_apply.py` pattern with a Region → Osm chain; asserts the standardized parquet is on disk under the project's standardized_dir.

### Slice 2 — `OsmLoader` Mode B (AOI auto-fetch via Geofabrik)

**Scope:** the AOI-driven fetch path. Standardize / curated unchanged from slice 1.

- `fetch_raw`: when `source_path is None`, derive AOI from upstream RegionLoader; call QuackOSM auto-region selection; download to staging temp dir with chunked-write + sha256; verify against upstream MD5; rename atomically to content-addressed landing per the M7 round-7+8 hardened pattern.
- Source-URL stability: prefer AWS S3 mirror's per-snapshot MD5 over Geofabrik's mutable `-latest.osm.pbf`. Document the fallback chain in the `metadata_json`.
- New `OsmLoaderParams.fetch_strategy: Literal["operator", "auto"] | None = None` for explicit override; default infers from presence/absence of `source_path`.

**Acceptance:**
- Tier 2 unit: monkeypatch QuackOSM auto-region call; assert the loader composes the right URL + MD5 verification path.
- Tier 4 integration: against a small real-world AOI (e.g. Monaco), full Region → OsmLoader chain downloads a real PBF, standardizes, persists. Marked `@pytest.mark.network` so offline CI skips.
- Reproducibility: re-apply with the same AOI + same upstream snapshot reuses the prior ingestion_run (M6 idempotency).

### Slice 3 — `PoiLoader` (Layer 1 + Layer 2)

**Scope:** consume Standardized GeoParquet and emit curated POI features per WHO destination category. Industry-aligned design (see "Two-layer POI taxonomy" above) validated by external research before implementation.

**Layer 1 vendoring**:
- Vendor `openstreetmap/id-tagging-schema` under `src/ghsci/loaders/data/taxonomies/id_presets/<release_version>/` — pinned to a specific upstream release tag. Refresh = scheduled PR-based bump (humans review the diff); never runtime fetch.
- New module `src/ghsci/loaders/taxonomies/id_presets.py` — load + version-introspect the vendored JSON; expose preset lookups (preset_id → tag predicate, preset_id → human label, preset_id → categories).
- The loaded preset version is recorded in every `IndicatorResult.lineage_json` (slice 3 carries `id_presets_version` through the curated batch metadata; the indicator layer surfaces it in M9+).

**Layer 2 overlay**:
- `src/ghsci/loaders/data/who_destinations.yaml` — declarative YAML (Pydantic-validated) with one entry per WHO destination category (17 categories seeded from legacy `osm_destination_definitions.csv`).
- Each entry: `category_slug` (e.g. `groceries`), `feature_type_slug` (e.g. `poi_grocery`), `match` (rule expression — AND/OR/NOT/IN/IS NOT NULL/MATCHES; can `select` an iD preset by id OR write raw tag predicates), `dedup` (`distance_m: int`, `prefer: polygon | node | either`).
- Pydantic IDL: `WhoDestinationsConfig`, `DestinationRule`, `MatchExpression` (recursive union of AND/OR/NOT/atom).

**Operator extensions**:
- `ProjectConfig.sources.osm.custom_destinations: list[CustomDestination]` — name + lat + lon + category + epsg. Inject city-specific POIs.
- `ProjectConfig.sources.osm.layer2_overlay: dict[str, DestinationRule] | None` — extend Layer 2 with city-specific rules (matches OpenPOIService's `categories_docker.yml` pattern).

**Loader implementation** (`src/ghsci/loaders/builtins/poi.py`):
- `PoiLoader`, upstream `["region", "osm"]`. Pure-derivation single-step (no fetch_raw / standardize — consumes upstream OsmLoader's Standardized parquet via the LoaderRunResult passed to `derive`).
- Reads the parquet via DuckDB-spatial; for each Layer 2 rule, runs the predicate as a DuckDB SQL clause; deduplicates per category (DuckDB-spatial `ST_DWithin` on category + name); centroids ways/relations via `ST_Centroid`; merges custom_destinations.
- Emits one `FeatureWrite` per matched + deduplicated POI with the right `feature_type_slug`. Records per-POI `quality_flags` + `name_languages` + flattened `address` struct in `attributes_json`.
- Expectations (`PoiExpectations`): `expected_min_pois_per_category: dict[str, int] = {}` (operator-tunable; default empty = no gate fires by default).

**Acceptance**:
- Tier 2 unit: rule-expression Pydantic IDL validates AND/OR/NOT/IN/IS NOT NULL/MATCHES correctly; rejects malformed expressions loud at load time.
- Tier 2 unit: synthetic Standardized parquet with known tags → PoiLoader emits one Feature per matching record per category.
- Tier 2 unit: dedup behavior — POI tagged on BOTH a node and a containing way emits 1 feature, not 2; `prefer=polygon` picks the way; `_source_element_count == 2` recorded.
- Tier 2 unit: per-POI quality flags populated correctly (has_name, has_address, source_element_type).
- Tier 2 unit: layer2_overlay correctly extends Layer 2 without mutating the vendored config (operator override of a Bogotá `marketplace:type=informal` rule).
- Tier 3 contract: against both backends, end-to-end Region → Osm → Poi chain produces curated POI rows.
- Tier 4 integration: zero-POI-in-category (when operator declared `expected_min_pois_per_category`) fires `ExpectationSuiteFailed` with `error_code='value_out_of_range'`.

**Out of scope for slice 3** (deferred per industry-research recommendations):
- `OvertureLoader` / `FoursquareLoader` enrichment loaders (v1.x).
- `opening_hours` parsing.
- Wikipedia / Wikidata link resolution.

### Slice 4 — `NetworkLoader` (OSMnx-driven)

**Scope:** street-network derivation for accessibility computations.

- Create `NetworkLoader` upstream-of `["region", "osm"]`. Reads Standardized parquet (or re-reads the raw PBF — TBD per perf budget).
- Use OSMnx `graph_from_polygon(..., network_type='walk', custom_filter=<pedestrian filter>)`.
- Apply `consolidate_intersections(tolerance=...)` per legacy parity.
- Optional `connection_threshold` pruning (drop islands < N meters).
- Multi-polygon iteration via `nx.compose` for AOIs with islands.
- Persist as a serialized graph artifact (pickle/GraphML) referenced in lineage_json. NO pgRouting.
- Expectations: `expected_min_edges`, `expected_min_nodes`.

**Acceptance:**
- Tier 2 unit: synthetic small AOI → graph has expected edge/node counts; consolidate_intersections actually merged near-coincident nodes.
- Tier 3 contract: parameterized backends; persisted graph artifact referenced correctly via the curated batch.
- Tier 5 perf: 1k-edge graph extraction completes in < 30s.

### Slice 5 — `OpenSpaceLoader` (port of legacy SQL)

**Scope:** port the 88 open-space SQL fragments from `osm_open_space.yml`.

- Create `OpenSpaceLoader` upstream-of `["region", "osm"]`.
- Translate inclusion / exclusion / water / linear-feature criteria into DuckDB-spatial SQL templates against the Standardized GeoParquet.
- Polygon clustering via DuckDB-spatial `ST_ClusterDBSCAN` (analogous to PostGIS `ST_ClusterWithin`).
- Public-access boolean cascade: declarative rules in YAML, evaluated against tag predicates.
- Emits `feature_type_slug='open_space'` Features.
- Expectations: `expected_min_open_spaces` (default 1; AOIs with no public open space are likely a config error).

**Acceptance:**
- Tier 2 unit: synthetic Standardized parquet with known leisure/landuse tags → OpenSpaceLoader emits the expected features with correct geometry + public-access flag.
- Tier 3 contract: parameterized backends, end-to-end chain.
- Tier 4 integration: water-only AOI fires `ExpectationSuiteFailed` with structured `error_code`.

## Files changed

**Modified:**
- `pyproject.toml` — add `quackosm>=0.17`.
- `src/ghsci/loaders/__init__.py` — register the four new loaders.

**Created:**
- `src/ghsci/loaders/builtins/osm.py` — `OsmLoader` (slice 1+2).
- `src/ghsci/loaders/builtins/poi.py` — `PoiLoader` (slice 3).
- `src/ghsci/loaders/builtins/network.py` — `NetworkLoader` (slice 4).
- `src/ghsci/loaders/builtins/open_space.py` — `OpenSpaceLoader` (slice 5).
- `src/ghsci/loaders/taxonomies/__init__.py` (slice 3).
- `src/ghsci/loaders/taxonomies/id_presets.py` — vendored-preset loader + version introspection (slice 3).
- `src/ghsci/loaders/taxonomies/match_expression.py` — Pydantic IDL for the AND/OR/NOT/IN/IS NOT NULL/MATCHES rule grammar (slice 3).
- `src/ghsci/loaders/data/taxonomies/id_presets/<release>/` — vendored iD-tagging-schema JSON, version-pinned (slice 3).
- `src/ghsci/loaders/data/who_destinations.yaml` — WHO-aligned Layer 2 overlay (slice 3).
- `tests/unit/test_osm_loader.py`, `test_poi_loader.py`, `test_network_loader.py`, `test_open_space_loader.py`.
- `tests/contract/test_osm_loader_contract.py` — backend-parameterized.
- `tests/contract/test_poi_loader_contract.py` — backend-parameterized (slice 3).
- `tests/integration/test_osm_auto_fetch.py` (slice 2, marked `@pytest.mark.network`).
- `tests/e2e/test_osm_apply.py` — Region → OsmLoader chain.

## Verification

```bash
make test-fast        # decorator + unit + contract; mandatory floor every slice
make test-pre-merge   # + integration; pre-merge cadence
make test-e2e         # release cadence
make test-perf        # slice 4 baseline
make lint
```

## Reuse / DRY notes

- Loader contract (`@source_loader`, `fetch_raw`/`standardize`/`to_curated`, `LoaderContext`, `RawAsset`/`StandardizedAsset`/`CuratedWriteBatch`) is unchanged — slice 1 is purely a new builtin.
- `_stage_source_file` (M6 uploads sandbox) keeps applying to operator-supplied PBF inputs.
- `apply_curated_write_batch` (M4 atomicity) keeps applying.
- `bulk_insert_features`'s content-equality no-op + deterministic-id semantics (M6 fix #28 + M7 review fixes) keep re-applies stable for POI / open-space features.
- The chunked read-hash-write streaming pattern from M7 round 6/7 (per-run staging dir, atomic Path.rename, exception-safe cleanup) ports directly to `OsmLoader.fetch_raw` Mode B.
- M7's CRS gate pattern + heterogeneous-source detection ports to `OsmLoader.standardize` (single-PBF case is trivial; multi-PBF "merge tile sets" is out of M8 scope).

## Open architecture decisions

These are flagged here so they're not silently decided in code:

1. **AWS S3 mirror vs Geofabrik HTTPS** as the upstream of choice for Mode B. AWS gives stable per-snapshot MD5s; Geofabrik gives daily mutable URLs. Plan: prefer AWS, fall back to Geofabrik. Slice 2 must validate this against rate limits and license terms.

2. **iD-tagging-schema vendoring strategy**: pin to a specific commit hash and re-fetch on a known cadence (monthly?), or pull at runtime via a refresh job? Slice 3 lands the decision; defaults to vendored JSON checked into the repo.

3. **NetworkLoader graph persistence**: pickle vs GraphML vs DuckDB-stored adjacency. Slice 4 picks based on disk size + load-time benchmarks against a real city.

4. **Open-space SQL translation strategy**: declarative YAML rules evaluated by a Python interpreter, OR templated DuckDB SQL generated from the legacy fragments. Slice 5 lands the decision.
