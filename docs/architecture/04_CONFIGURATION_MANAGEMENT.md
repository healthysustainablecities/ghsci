# Configuration Management

Configuration is a product interface, not merely a file format. GHSCI must support both reproducible YAML workflows and a primary web UI backed by generated forms. Both interfaces operate on the same typed project config model.

## Two-layer model: app-dependent vs project/user-dependent

The single most important architectural distinction in configuration is:

| Layer | Owns | Who can change it | Where it lives |
|---|---|---|---|
| **A. App-dependent** (not user-dependent) | The catalog of *what the app can do*: registered indicators, loaders, reports, materializers; supported languages and their fonts; standard CRS definitions; reference benchmark datasets shipped with the platform; default loader-config assets (e.g. default `osm_destination_definitions.csv`); default indicator parameters. Also the deployment knobs: storage backend, worker pool sizes, OpenLineage transport. | The operator (deployment knobs) or the engineering team (app catalog ships with each release). | (a) `GHSCI_*` environment variables for deployment knobs. (b) Code + bundled assets for the app catalog. Exposed read-only to clients via `GET /api/v1/catalog/*` endpoints. |
| **B. Project/user-dependent** | The user's intent for *this* project: region definition, source selections, indicator selections, scenarios, custom aggregations, custom destinations, project documentation, report selections, project-specific data files (policy review xlsx, GTFS feeds, custom intersection data), and project-level overrides of indicator parameters where the app default is wrong for this project. | The user (via web form, YAML, or API). | A typed `ProjectConfig` Pydantic model, snapshotted to `project_config_snapshot.config_json` per `06_CANONICAL_DATA_MODEL.md`. |

**This distinction is load-bearing.** A user editing their project never needs to know whether a value is a deployment knob or an app-catalog default — they see only their project intent. But the architecture must keep the layers separate so that:

- Upgrading the app (new indicator, new report template, new bundled benchmark) doesn't require editing every user's config.
- Operators can tune deployment knobs without re-saving every project.
- Users own only their project's intent — region, sources, selections, scenarios — and inherit everything else from the app.

The legacy GHSCI mixes these. A legacy region YAML carries indicator catalog metadata, report figure definitions, the 25-city benchmark mean/sd values, default soft-threshold slopes, default OSM destination tag rules, default open-space SQL fragments, and the supported-language list — all of which are app-level. The new architecture **lifts every app-dependent field out of the project config**; users carry only their selections and project-specific data.

**No backward compatibility with legacy YAML.** The new `ProjectConfig` is a clean greenfield design — it does not parse legacy YAML, does not carry legacy field names, and does not preserve the legacy file structure. The legacy reference repo is read for *concept inventory* (what notions exist that users care about); the new shape is designed for clarity, not for compatibility. Users with legacy projects re-author their config in the new shape; the system regenerates canonical state from intent + sources per the no-backward-compat posture in `20_MIGRATION_STRATEGY.md`. The practical payoff: per-project config drops from ~500 lines (legacy region YAML) to roughly 100 lines of intent + selections + project- specific data.

### Layer A in detail

- **A1 — Deployment config (`DeploymentConfig`).** `pydantic-settings` model. Read once at process start from `GHSCI_*` environment variables. Per `16_SECURITY_AND_DEPLOYMENT.md`. Operator-changeable; users never see it.
- **A2 — App catalog.** Ships with the app codebase + bundled assets. Includes registered indicators / loaders / reports / materializers (synced from Python decorators per `09_INDICATOR_LIFECYCLE.md`); supported languages with font requirements (`13_REPORTS.md`, `18_FRONTEND_ARCHITECTURE.md`); standard CRS lookups; reference benchmark datasets (25-city p25/p50/p75; walkability z-score mean/sd — shipped as `data_source` rows with `integration_role='reference_benchmark'`); default loader-config assets (default OSM destination tag rules, default open-space SQL fragments) under `src/ghsci/loaders/defaults/`; default indicator parameter values (declared in `@indicator` `parameters` JSON Schemas); closed enum vocabularies (relationship kinds, value types, computation kinds, quality flags). Exposed to clients via the catalog API surface (see "App catalog API endpoints" below).

#### Deployment config schema (Layer A1)

```text
DeploymentConfig (Pydantic BaseSettings; env prefix `GHSCI_`,
                  nested delimiter `__`; e.g. GHSCI_SERVER__ENABLE_DOCS=false)

  edition                            str                 = "community" # "server" defaults storage to postgres

  storage: StorageSettings
    backend                          str                 = "duckdb"  # adapter registry name; "postgres" in the server edition
    dsn / app_dsn                    SecretStr | None    = None      # server-backed adapter only
    schema_name                      str                 = "ghsci"   # server-backed adapter only
    pool                             ConnectionPoolSettings          # min 1, max 10, timeouts; server-backed only
    data_dir                         Path                = "data"    # single storage root
    global_db_path                   Path                = "data/global.duckdb"   # derives from data_dir if unset
    project_db_dir                   Path                = "data/projects"        # derives from data_dir if unset
    uploads_dir                      Path | None         = None      # upload sandbox; required for prod
    uploads_max_size_bytes           int                 = 1073741824 # 1 GiB cap per upload
    uploads_quota_bytes              int | None          = 21474836480 # 20 GiB of uploads per account
    uploads_reserve_bytes            int                 = 5368709120 # free space an upload must leave
    uploads_per_hour                 int                 = 60        # uploads one account may start per hour
    allow_unrestricted_uploads       bool                = False     # explicit opt-out of the sandbox (dev only)
    geometry_shredding_min_rows      int                 = -1
    auth_db_path                     Path | None         = None      # derives from data_dir if unset

  queue: QueueSettings
    backend                          str                 = "local"   # crash-isolated subprocesses of the API

  executor: ExecutorSettings
    cpu_workers                      int                 = max(1, cpu_count - 1)
    max_concurrent_applies           int                 = 3
    worker_memory_limit_bytes        int                 = 25769803776 # 24 GiB; 0 disables
    host_memory_reserve_bytes        int                 = 2147483648  # 2 GiB for API/OS
    worker_scratch_limit_bytes       int                 = 42949672960 # 40 GiB; 0 disables
    resource_poll_interval_s         float               = 2.0
    network_backend_rollout_mode     Literal["configured", "legacy_osmnx_xml", "columnar_v1"] = "configured"
    indicator_workers                int                 = 1
    run_timeout_s                    int                 = 7200
    statement_timeout_s              int                 = 1800
    reconcile_orphaned_at_startup    bool                = True # stale-row reconciliation on boot
    apply_in_subprocess              bool                = True
    admission_marker_path            Path | None         = None

  server: ServerSettings             # bind address/port are uvicorn's --host/--port, not settings
    body_size_limit_mb               int                 = 10
    db_max_pending_requests          int                 = 16
    db_admission_timeout_s           float               = 2.0
    db_max_concurrent_execution      int                 = 8
    enable_docs                      bool                = True  # set False on any reachable host
    frontend_dir                     Path | None         = None
    serve_frontend                   bool                = False

  cors: CorsSettings
    allow_origins                    list[str]           = []    # same-origin SPA needs no CORS grant
    allow_credentials                bool                = False
    max_age_s                        int                 = 86400

  lineage: LineageSettings           # OpenLineage emission
    transport                        Literal["file", "http"] = "file"
    file_path                        Path | None         = "<storage.data_dir>/logs/openlineage"

  logging: LoggingSettings
    format                           Literal["json", "text"] = "json"
    level                            Literal["DEBUG", …, "CRITICAL"] = "INFO"

  geocoding: GeocodingSettings       # RegionLoader kind="place" (Nominatim)
    provider                         Literal["nominatim"] = "nominatim"
    endpoint                         str                 = "https://nominatim.openstreetmap.org"
    user_agent                       str                 = "ghsci/2 (+…)"  # ToS: descriptive, non-empty
    timeout_s                        int                 = 30
    max_results                      int                 = 10
    min_interval_s                   float               = 1.0   # ToS: ≤1 req/s on the public endpoint
    max_retries                      int                 = 3

  cache: CacheSettings               # server-side caching (cachelib) — see CACHING.md
    enabled                          bool                = True   # global kill-switch
    dir                              Path                = "data/cache"  # derives from data_dir if unset
    loader_max_bytes                 int                 = 21474836480 # 20 GiB loader source cache
    geocoding                        {backend,ttl_s,threshold} = {file, 7d, 2048}  # Nominatim policy
    region_preview                   {backend,ttl_s,threshold} = {file, 30d, 2048}
    map_tiles                        {backend,ttl_s,threshold,max_bytes} = {file, 7d, 1024, 512 MiB}
                                                                  # file = one SQLite database (CACHING.md)
    gtfs_check                       {backend,ttl_s,threshold} = {file, 6h, 4096}
    default                          {backend,ttl_s,threshold} = {memory, 1h, 2048}

  spatial_serving: SpatialServingSettings
    pmtiles_enabled                  bool                = True
    tippecanoe_path                  str                 = "tippecanoe"
    materialization_timeout_s        int                 = 600
    snapshots_enabled                bool                = True
    snapshot_retention               int                 = 2

  gtfs: GtfsSettings                 # public-transport (GTFS) service-fetch keys
    transitland_api_key              secret | None       = None   # GHSCI_GTFS__TRANSITLAND_API_KEY;
                                                                  # downloads existing Transitland feeds only
                                                                  # (discovery is Mobility Database, keyless);
                                                                  # never stored with a run or hashed.

  auth: AuthSettings                 # multi-user authentication — see 21_MULTI_USER.md
    mode                             Literal["disabled", "bootstrap", "enforced"] = "disabled"
    …                                                             # secret, session, invite and rate-limit knobs

  mail: MailSettings                 # invitation mail
    mode                             Literal["manual", "smtp"] = "manual"
    …                                                             # SMTP transport, host, credentials
```

Loaded once at process start from environment variables (`pydantic-settings`).
Every field, with its type, default and environment variable, is in
[`CONFIGURATION_REFERENCE.md`](CONFIGURATION_REFERENCE.md) §4. There is no `ui`
section. A setting the project retired is dropped on read rather than refused
(`_RETIRED_SETTINGS` in `settings/deployment.py`), so a stale `.env` key cannot
stop the API.

#### App catalog API endpoints (Layer A2)

All read-only. ETag + `Cache-Control: public, max-age=300, must-revalidate` per `17_API_DESIGN.md` (catalog values change only at app release, so 5-min client cache is generous).

**Implementation status (per the milestone roadmap):** the endpoints listed below come online as their underlying registries land. The shape of each response is fixed at M1; the populated content arrives milestone-by-milestone.

| Endpoint | Implemented in | Notes |
|---|---|---|
| `/catalog/enums` | M1 | Closed-enum vocabularies + small seed languages/countries/CRS table. |
| `/catalog/loaders` | M1 (placeholders) → M5+ (real `@source_loader` entries) | M1 ships 5 placeholder rows so resolution + the API surface have a coherent registry; gated behind `GHSCI_M1_PLACEHOLDER_LOADERS=true` (default). M5/M7/M9 register real entries via decorators and the gate flips off. |
| `/catalog/presets` | M1 | In-process `DatasetPreset` registry; M3 adds the `catalog.dataset_preset` table backing it. |
| `/catalog/indicators*` | M5+ | Empty until `@indicator` decorators land. |
| `/catalog/reports` | M12 | Empty until `@report` decorators land. |
| `/catalog/feature-types` | M5+ | Empty until loaders register feature types. |
| `/catalog/data-sources` | M5+ | Empty until first apply produces `catalog.data_source` rows. |
| `/catalog/loader-configs` | M5+ | Empty until loaders register bundled config assets. |
| `/catalog/metrics` | rollup model (post-M10) | Indicators projected as **metric families** across grains (sample_point / grid_cell / region) — the consumption view of the `_rollups` model; backs the results explorer's grain selector. |

| Endpoint | Returns |
|---|---|
| `GET /api/v1/catalog/indicators` | Registered indicator definitions: `slug`, `name`, `description`, `category`, `version`, `computation_kind`, `result_grain`, `value_type`, `unit`, `valid_min`/`valid_max`, `aggregation_method`, `parameters_schema` (JSON Schema 2020-12), `inputs` (typed input list), `dependencies` (slugs), `materializations` (kinds). |
| `GET /api/v1/catalog/indicators/{slug}` | Single indicator detail. |
| `GET /api/v1/catalog/indicators/{slug}/dependencies` | Resolved upstream graph. |
| `GET /api/v1/catalog/loaders` | Registered loaders: `provider`, `integration_role`, `transformation_steps`, `standardized_contract`, `expected_update_frequency`, `produces_feature_types`, `produces_observation_keys`, `produces_relationship_kinds`, `parameters_schema`. |
| `GET /api/v1/catalog/reports` | Registered reports: `slug`, `name`, `category`, `output_kind`, `languages_supported`, `inputs`, `parameters_schema`. |
| `GET /api/v1/catalog/feature-types` | `type_slug`, `name`, `geometry_family`, `parent_type_slug`. |
| `GET /api/v1/catalog/enums` | Single endpoint returning all static-lookup vocabularies the frontend needs: `relationship_kinds` (closed enum: `spatial_containment`, `network_proximity`, `euclidean_proximity`); `value_types` (`numeric`, `integer`, `boolean`, `text`, `categorical`, `object`, `array`); `quality_flags` (`null`, `ok`, `low_coverage`, `imputed`, `interpolated`, `suspect`); `update_frequencies` (DCAT-aligned: `continuous`, `daily`, `weekly`, `monthly`, `annual`, `irregular`, `static`); `languages` (BCP 47 with name, name_native, script, font_required, direction); `countries` (ISO 3166-1 alpha-2 + GDP class + suggested metric CRS); `crs` (standard CRS reference table). One round-trip; aggressively cached (changes only on app release). |
| `GET /api/v1/catalog/presets` | Catalog-shipped datasets users may select via `SourceSelection.preset`. Each entry: `id`, `loader`, `default_params` (loader-specific dict), `metadata` (full `DatasetMetadata`: title, citations, attribution, license, methodology_url, coverage_temporal, coverage_spatial, upstream_version, source_url, update_frequency). Includes population presets — uploaded GHS-POP (`ghs_pop_2023a`) plus the auto-fetch datasets `worldpop_r2025a` and `ghsl_ghs_pop_r2023a` (whose `default_params` carry a `fetch` spec the loader downloads for the AOI at apply) — default OSM extracts, default urban-region (GHS-UCDB), 25-city walkability benchmark, etc. Filterable by `loader`. |
| `GET /api/v1/catalog/data-sources` | Currently-registered `catalog.data_source` rows visible across projects (read-only summary; includes bundled and custom). Distinct from `presets` (which is the *catalog of selectable templates*); this is the *registry of what has actually been used*. |
| `GET /api/v1/catalog/loader-configs` | Bundled loader-config assets: `id`, `loader_provider`, `loader_integration_role`, `kind` (e.g. `osm_destination_definitions`, `osm_open_space_rules`), `version`, `path` for download, `sha256`. |
| `GET /api/v1/catalog/metrics` | The indicator catalog grouped into **metric families**: each family is one conceptual metric with its per-grain member slugs (sample_point / grid_cell / region) and a preferred display grain. Backs the results explorer's family-picker + grain selector. |

### Layer B in detail

The `ProjectConfig` Pydantic model carries **only project-level intent**. Concretely:

- **Region**: name, country, year, boundary file (or place query), optional metric CRS override.
- **Source selections**: which population dataset, which OSM extract, which GTFS feeds (paths or service refs); plus provenance the user records for their own benefit (citation, licence note).
- **Indicator selection**: an explicit list of indicator slugs to compute (subset of the catalog from `GET /api/v1/indicators`).
- **Scenarios**: declared scenario overlays per `14_SCENARIO_ARCHITECTURE.md` (data model implemented; `ProjectConfig` has no `scenarios` section yet — config authoring is parked, see 14 "Status").
- **Custom aggregations**: user-defined areas of interest (school districts, building footprints, etc.) with aggregation rules.
- **Custom destinations / data**: user-supplied vector data the user wants treated as destinations or as project-specific source.
- **Project documentation**: authors, contact, citation overrides for this project's outputs.
- **Report selections**: which reports to render, in which languages (subset of the supported languages from the app catalog).
- **Project-specific data file references**: policy review xlsx, custom intersection data, etc.
- **Per-project parameter overrides**: optional. If the user wants `accessibility_distance=400` instead of the app default `500` for this project, they override here. Any field not overridden inherits the app default.

Notably **absent** from `ProjectConfig` (because they're A2 app-catalog, not B project-intent):

- Indicator definitions, math, parameter schemas.
- Report figure templates, figure ranges, tick labels, default colors.
- Reference benchmark values (25-city mean/sd, p25/p50/p75).
- Default OSM destination tag rules / open-space SQL fragments.
- Supported-language list, font requirements.
- Soft-threshold slope default value.
- Standard accessibility / neighbourhood distance defaults.
- The mode-to-route-type mapping for GTFS (Bus=3, Metro=1, etc.).

When a project doesn't override a default, the catalog default is used. When a project does override, the override is recorded in the snapshot and used.

#### Project config schema (Layer B)

`ProjectConfig` is the user-facing typed model. ~12 top-level fields, ~20 focused sub-models. Naming convention: snake_case, units suffixed (`_m` metres, `_s` seconds), plural for collections, `_path` for filesystem paths, `_url` for URLs, `_id` / `_slug` for catalog references, `kind` as the discriminator on tagged unions. Pydantic v2 strict mode (`extra="forbid"`).

**Implementation status (per the milestone roadmap):**

| Sub-model | Implemented in | Notes |
|---|---|---|
| `name`, `codename`, `description`, `region`, `metric_crs`, `default_source_crs`, `target_year`, `country`, `sources`, `documentation` | **implemented** | The fields needed to validate, snapshot, and apply. `default_source_crs` is only a fallback for CRS-less source files; it is not a project CRS. The acquisition buffer lives on the region as `region.buffer_m` (the legacy `study_buffer`). |
| `street_network: StreetNetworkConfig` | **implemented** (slice 1/2b) | Travel-mode `profile` + `pedestrian_sample_model` + topology + construction backend. Generic accessibility uses grid-derived origins; the sample model applies only to pedestrian walkability. |
| `sample_points`, `poi`, `open_space` (typed sections) | **implemented** (fast-follow) | The OSM-derived accessibility-pipeline *loader* knobs (see `accessibility.py`). `sample_points`/`poi` replace the former `sources.{sample_points,poi}_overrides` dicts. Open space keeps its fixed-legacy *definition* (the old `open_space_overrides` taxonomy section stays dropped) but exposes the operator-facing area filter `open_space.threshold`. The per-layer ingestion filters are `Threshold` value-objects applied in the loader Filter phase (`05_DATA_PIPELINE.md`): `sample_points.origin_pop_threshold` (off by default since 2026-09-11) and `open_space.threshold` are typed (`x-ui`-hintable) fields; the population filter rides on the untyped source `params` dict at `sources.population.params.threshold` (off by default — the grid stays complete). |
| `indicators: IndicatorSettings` | **implemented** | Per-indicator method/parameter configuration (`overrides` + `disabled`). Accessibility routing radius, density buffer, sample-point snap, and access-score thresholds live here as per-slug overrides. Indicator *selection* is still resolver-driven (auto-schedules the catalog; 44/45 when `sources.osm` is set). |
| `reports: ReportSelection` (and `LanguageContext`, `ProjectImage`) | planned (M12) | Lands with the `@report` decorator + multilingual rendering. |
| `scenarios: list[ScenarioDeclaration]` | data model only | Scenario tables/overlays/worker plumbing ship; the config + API surface is parked (slice 2c). |
| `custom_aggregations`, `custom_destinations`, `overrides: ProjectOverrides` | planned | Target-design sub-models; not yet fields on the model. |

```text
ProjectConfig

  # ---- Identity ----
  name                      str               # human-readable
  codename                  str               # URL-safe slug (lowercase, hyphens)
  description               str | None        = None

  # ---- Region (analytical scope) ----
  region                    RegionDefinition  # tagged union (file | place | bounds | wkt | geojson)
                                              #   .buffer_m float = 1600.0  # legacy study_buffer; buffers the AOI before extraction (0 disables)
  metric_crs                CRSReference      # references catalog (e.g. {id: "EPSG:5635"})
  default_source_crs        CRSReference | None = None  # fallback for CRS-less source files (not a project CRS)
  target_year               int               # YYYY
  country                   CountryReference  # references catalog (e.g. {code: "ES"})

  # ---- Sources (selections only) ----
  sources                   ProjectSources    # population (req) + osm (req) + gtfs + custom_data

  # ---- Processing config (typed top-level sections; IMPLEMENTED) ----
  aggregation               AggregationConfig   = LegacyGridAggregation(method="legacy_grid")  # the analysis lattice (discriminated union: legacy_grid, legacy GHSCI's 100 m grid (the default since 2026-10-08) | canonical g1 ladder 100/200/500/1000 m (ADR 0009) | metric_regular custom fishnet | raster_pixels legacy-parity; a zones variant is the planned custom-aggregation surface)
  population                PopulationConfig    = PopulationConfig()     # population value knobs (round_value + map display threshold)
  street_network            StreetNetworkConfig = StreetNetworkConfig()  # travel-mode profile, origin model, topology, construction backend
  sample_points             SamplePointsConfig  = SamplePointsConfig()   # origin sampling (interval_m, clip_to_grid_cells)
  indicators                IndicatorSettings   = IndicatorSettings()    # per-indicator overrides + disabled (routing radius, density buffer now live here as per-slug overrides)
  poi                       PoiConfig           = PoiConfig()            # POI destination taxonomy overlays
  # (open space has no config section — fixed legacy definition in code)

  # ---- What to compute (PLANNED — see status table; not yet fields) ----
  # indicators              IndicatorSelection           # v1: resolver auto-schedules the catalog (44/45 when sources.osm set)
  # reports                 ReportSelection
  # scenarios               list[ScenarioDeclaration]    = []   # data model exists; config/API surface parked (slice 2c)

  # ---- Project-specific extensions (PLANNED — not yet fields) ----
  # custom_aggregations     → lands as the ``aggregation`` union's ``zones`` variant (uploaded polygons)
  # custom_destinations     list[CustomDestinations]     = []
  # overrides               ProjectOverrides | None = None

  # ---- Citation / attribution ----
  documentation             ProjectDocumentation = ProjectDocumentation()

  # ---- Project-specific data files + locale ----
  # policy_review_path     Path | None       = None     # xlsx (planned: not a field yet)
  # timezone               str | None        = None     # IANA tz; defaults to deployment (planned: not a field yet)
```

> The commented groups are target-design sub-models (see the status table above
> and the sub-model sections below) that are **not yet fields** on the current
> model. v1 has no `indicators` selection field — the resolver auto-schedules the
> catalog — and travel mode is a *run dimension* (`street_network.profile` →
> `indicator_result_set.network_mode`), not a config selection.

##### Sub-models — Region

```text
RegionDefinition  (tagged union; discriminator = "kind")

  RegionFromFile
    kind                              Literal["file"]              = "file"
    path                              Path                         # geojson / shp / gpkg
    layer                             str | None                   = None
    where                             str | None                   = None  # SQL-style filter
    # legacy urban-centre intersection: point `path` at the urban polygon
    # with a `where` filter — the urban polygon IS the region.

  RegionFromPlace
    kind                              Literal["place"]             = "place"
    query                             str  # natural-language place query (Nominatim-resolvable)

  RegionFromWKT
    kind                              Literal["wkt"]               = "wkt"
    wkt                               str
    crs                               str                          = "EPSG:4326"

  RegionFromGeoJSON
    kind                              Literal["geojson"]           = "geojson"
    geojson                           dict[str, Any]               # RFC 7946 / EPSG:4326

  RegionFromBounds
    kind                              Literal["bounds"]            = "bounds"
    bbox                              tuple[float, float,
                                            float, float]          # lon_min, lat_min, lon_max, lat_max
    # always EPSG:4326 (no crs knob); use kind="file" for other CRS
```

##### Sub-models — Sources

The architecture cleanly separates **three orthogonal concerns** for any data source: *provenance* (where the bytes come from), *loading parameters* (how the loader processes them), and *dataset metadata* (what the data is, who made it, how it should be cited). Conflating these — as the legacy `year: int` field did — produces fragile configurations and unattributable reports. The shape below keeps them distinct.

```text
ProjectSources

  population            SourceSelection                            # required
  osm                   SourceSelection                            # required (mandatory; no population-only mode)
  gtfs                  list[SourceSelection]               = []
  custom_data           list[SourceSelection]               = []
```

Every slot uses one uniform `SourceSelection` shape. Multi-instance roles (multiple GTFS feeds, multiple custom uploads) use a `list`. Note `ProjectSources` carries **only source selections** — the derive-only loaders' processing knobs live in typed top-level sections (`street_network`, `sample_points`, `accessibility`, `poi`, `open_space`), not in `*_overrides` dicts. See `CONFIGURATION_REFERENCE.md` §2.6–§2.7 for those sections' fields.

```text
SourceSelection  (Pydantic; extra="forbid")

  loader          str                                # required; references
                                                          # catalog.loader.slug
                                                          # (validated at save time
                                                          #  against /catalog/loaders)

  preset   str | None              = None     # references
                                                          # catalog.dataset_preset.id
                                                          # (validated at save time);
                                                          # when set, default_params
                                                          # and metadata are inherited

  params               dict[str, Any]          = {}       # loader-specific params
                                                          # validated against the
                                                          # loader's params_json_schema
                                                          # (one Pydantic model per
                                                          #  loader; the schema is
                                                          #  served from
                                                          #  /catalog/loaders/{slug});
                                                          # merged on top of any
                                                          # bundled default_params

  metadata             DatasetMetadata | None  = None     # when preset
                                                          # is set: merged on top of
                                                          # the bundled metadata —
                                                          # user-supplied fields win
                                                          # field-by-field;
                                                          # required when
                                                          # preset is None
                                                          # (custom uploads must
                                                          #  declare citation +
                                                          #  license)
```

Resolution rule (applied at save time and again at apply time, so both the saved intent and the snapshot agree):

```text
def resolve(selection: SourceSelection) -> ResolvedSource:
    if selection.preset is not None:
        bundled = catalog.dataset_preset[selection.preset]
        params   = {**bundled.default_params, **selection.params}
        # user-supplied metadata fields override the bundled defaults
        # field-by-field; unspecified user fields inherit from bundled
        metadata = bundled.metadata.merge(selection.metadata)
    else:
        if selection.metadata is None:
            raise ValidationError("custom (non-bundled) source requires "
                                  "metadata with citation + license")
        params   = selection.params
        metadata = selection.metadata
    return ResolvedSource(loader=selection.loader,
                          params=params,
                          metadata=metadata)
```

The resolved value is what flows into `catalog.data_source` rows at first apply (filling typed columns the reports read directly), and the resolved object is **frozen into the snapshot's `config_json`** so re-applying an old snapshot cites the original metadata even if the bundled catalog entry has since been updated upstream.

##### `DatasetMetadata`

Structured because reports cite, attribute, date, and license the data they render. Free-form `metadata_json` blobs are not enough — reports branch on these fields.

```text
DatasetMetadata  (Pydantic; extra="forbid"; all fields optional individually,
                  but preset and metadata together must produce
                  a record with non-null citations, attribution, license,
                  and coverage_temporal — enforced at the resolution step)

  # ---- Identity (UI + report display) ----
  title                str | None              = None     # "Global Human Settlement
                                                          #  Population"
  short_name           str | None              = None     # for figure captions

  # ---- Citation block (multi-citation: data + methodology paper, etc.) ----
  citations            list[str]               = []       # rendered for reports
  attribution          str | None              = None     # "© European Commission JRC"
  license              str | None              = None     # SPDX preferred:
                                                          # "CC-BY-4.0", "ODbL-1.0"
  methodology_url      HttpUrl | None          = None

  # ---- Coverage (queryable; appears in report figures + UI catalogs) ----
  coverage_temporal    DateRange | None        = None     # what period the data
                                                          # describes (not when it
                                                          # was published — that's
                                                          # upstream_version)
  coverage_spatial     str | None              = None     # "Global", country code
                                                          # (ISO 3166-1 alpha-3),
                                                          # or bbox

  # ---- Provenance (filled by loader at first apply; snapshot-pinned) ----
  upstream_version     str | None              = None     # e.g. "GHS-POP-2023A",
                                                          # "Geofabrik 2024-03-15"
  retrieved_at         datetime | None         = None     # UTC, RFC 3339
  source_url           HttpUrl | None          = None
  update_frequency     Literal["continuous",
                               "daily",
                               "weekly",
                               "monthly",
                               "annual",
                               "irregular",
                               "static"] | None    = None
                                                          # aligned with DCAT
                                                          # accrualPeriodicity vocabulary
                                                          # (CONT/DAILY/WEEKLY/MONTHLY/
                                                          #  ANNUAL/IRREG/NEVER)

  # ---- Free-form ----
  notes                str | None              = None
```

##### How "year" splits cleanly

The legacy code used `year: int = 2020` for three different things; the new shape keeps them separate:

| Concept | Lives in | Example |
|---|---|---|
| Which *edition* of the dataset to fetch | `preset` (or `metadata.upstream_version`) | `"ghs_pop_2023a"` |
| Which *temporal slice* within the edition to use | `params.<loader-defined-key>` (each loader picks the natural domain term), or the project `target_year` for the population raster | for population: the project `target_year` (the `raster_grid_loader` has no year param); for GTFS: `params.representative_date`; for satellite imagery: `params.acquisition_date` |
| What *period the data describes* | `metadata.coverage_temporal` | `DateRange(2020-01-01, 2020-12-31)` |

A reviewer reading the YAML always knows which "2020" they are looking at.

##### Worked example — bundled (the common case)

```yaml
sources:
  population:
    loader: raster_grid_loader          # the general-purpose raster loader
    preset: ghs_pop_2023a               # default_params + metadata inherited
    params:
      source_path: ./data/ghs_pop_2020.tif   # the population raster; grid +
                                             # attribute params are resolver-owned
                                             # (the temporal slice is the project
                                             # target_year, not a loader param)

  osm:
    loader: osm_loader
    preset: osm_geofabrik_planet_latest

  gtfs:
    - loader: gtfs_loader
      preset: null
      params:
        path: ./data/sydney_metro.zip
        representative_period_start: 2024-03-04
        representative_period_end:   2024-03-10
      metadata:
        title: "Sydney Trains GTFS feed (March 2024)"
        citations: ["Transport for NSW. Sydney Trains GTFS, March 2024."]
        attribution: "Transport for NSW"
        license: "CC-BY-4.0"
        coverage_temporal: { from: "2024-03-04", to: "2024-03-10" }
        coverage_spatial:  "AU-NSW"
        source_url: https://opendata.transport.nsw.gov.au/...
        update_frequency: weekly

  custom_data:
    - loader: raster_grid_loader            # the general-purpose raster loader
      preset: null
      params:
        source_path: ./data/heat_island_2023.tif
        band: 1
      metadata:                          # required for custom uploads
        title: "City heat-island index (2023)"
        citations: ["City Environmental Agency. Heat Island Mapping Report, 2023."]
        attribution: "City Environmental Agency"
        license: "CC-BY-4.0"
        coverage_temporal: { from: "2023-06-01", to: "2023-08-31" }
        coverage_spatial:  "City of Melbourne"
```

Bundled selections are short. Custom uploads carry their citation + license — the system rejects custom selections that do not, because reports cannot cite anonymous data.

> **v1 apply gate:** `custom_data` selections validate and snapshot, but no loader is wired for them yet. `validate_static_apply_config` rejects a non-empty `custom_data` with a clear "not yet supported at apply" error rather than silently ignoring the data mid-apply.

##### Sub-models — Indicators / reports

```text
IndicatorSelection
    slugs                             list[str]                    = []
                                      # validated against /catalog/indicators
                                      # empty = use the catalog's default selection
    overrides                         dict[str, dict[str, Any]]    = {}
                                      # slug -> {param_name: value}

ReportSelection
    slugs                             list[str]                    = []
                                      # validated against /catalog/reports
    languages                         list[str]                    = ["en"]
                                      # BCP 47 codes; subset of /catalog/languages
    per_language                      dict[str, LanguageContext]   = {}
                                      # keyed by language code
    images                            list[ProjectImage]           = []
    publication_ready                 bool                         = False
    doi                               str | None                   = None

LanguageContext                       # the user's own city-specific text
    city_name                         str
    country_name                      str
    summary                           str
    context_blocks                    dict[str, str]               = {}
                                      # keys: "city_context",
                                      #       "demographics_health_equity",
                                      #       "environmental_disaster",
                                      #       "levels_of_government",
                                      #       "additional_context"
                                      # any key absent inherits the
                                      # translation catalog's default

ProjectImage
    role                              Literal["hero",
                                              "secondary",
                                              "square_a",
                                              "square_b"]
    path                              Path  # jpg/png
    description                       str | None                   = None
    credit                            str | None                   = None
```

##### Sub-models — Scenarios

```text
ScenarioDeclaration                                                          # active in v1
    name                              str                          # project-unique
    description                       str | None                   = None
    parent_scenario                   str | None                   = None
                                      # name of another scenario (chained)
    deltas                            list[ScenarioDelta]          = []

ScenarioDelta                         # tagged union; discriminator = "kind"
                                      # kinds per 14_SCENARIO_ARCHITECTURE.md:
                                      #   feature_add, feature_remove,
                                      #   observation_override,
                                      #   observation_remove,
                                      #   relationship_add,
                                      #   relationship_remove
```

##### Sub-models — Custom analytical extensions

```text
CustomAggregation                     # user-defined area of interest
    name                              str
    source_path                       Path
    id_field                          str
    keep_columns                      list[str]                    = []
    aggregation_source                Literal["sample_point",
                                              "grid_cell"]
    weight_attribute                  str | None                   = None
                                      # e.g. "population_total" for
                                      # population-weighted aggregation
    aggregate_within_distance_m       float | None                 = None
                                      # distance-buffered aggregation
                                      # (mutually exclusive with intersection)
    note                              str | None                   = None

CustomDestinations                    # user-supplied POI dataset
    name                              str
    source_path                       Path
    name_field                        str
    description_field                 str | None                   = None
    coordinate_columns                tuple[str, str] | None       = None
                                      # (lon, lat) for CSV; absent for
                                      # geometry-bearing files
    crs                               str                          = "EPSG:4326"
    citation                          str | None                   = None
```

##### Sub-models — Documentation and overrides

```text
ProjectDocumentation
    authors                           list[str]                    = []
    contact_name                      str | None                   = None
    contact_email                     EmailStr | None              = None
    contact_position                  str | None                   = None
    project_url                       AnyUrl | None                = None

# A single `ProjectOverrides` model is NOT implemented. The processing knobs it
# was sketched to hold are the typed top-level sections instead (each optional,
# omitted → catalog/loader defaults):
#   accessibility_distance_m       -> accessibility.accessibility_distance_m
#   neighbourhood_distance_m       -> accessibility.density_buffer_m
#   sample_point_spacing_m         -> sample_points.interval_m
#   study_region_buffer_m          -> region.buffer_m
#   osmnx_intersection_tolerance_m -> accessibility.intersection_count_tolerance_m
#       (legacy used it only for the intersection *count*, rebuild_graph=False;
#        the routing graph is never consolidated)
#   pedestrian_network_filter      -> a versioned profile in
#                                     network_profiles.NETWORK_PROFILES
# (soft_threshold_slope is an indicator-kernel parameter, not project config.)
```

##### Sub-models — Catalog references

```text
CRSReference
    id                                str  # e.g. "EPSG:5635"
                                      # validated against /catalog/crs

CountryReference
    code                              str  # ISO 3166-1 alpha-2 (e.g. "ES")
                                      # validated against /catalog/countries
```

## UI presentation hints (`x-ui` vendor extension)

The web form is generated from `ProjectConfig.model_json_schema()`
(`GET /api/v1/config/schema`). Presentation hints that the data schema can't express
ride along as a single **co-located vendor extension** per field —
`Field(json_schema_extra={"x-ui": {...}})` — keeping one source of truth (the model)
rather than a parallel uiSchema that drifts. The extension is **purely presentational**:
Pydantic ignores it for validation, the permissive draft save is unaffected, and the
YAML editor's AJV (`strict:false`) ignores unknown keywords. All UI hints live under the
one `x-ui` object (extensible: `advanced` now, `order`/`widget`/`group` later); when the
schema-driven form engine lands it derives its uiSchema from `x-ui`.

**`advanced`** — render the field inside a collapsed "Advanced settings" disclosure
(`AdvancedSection.svelte`), hidden until explicitly requested. A field is **advanced** iff
**all three**: (1) optional with a safe default (required/core inputs — region, country,
year, sources — are never advanced); (2) rarely changed (typical users reach correct
results without touching it); (3) expertise- or risk-gated (needs domain knowledge, and/or
a wrong value silently degrades quality). Quick test: *"a typical user never touches it and
gets correct results; touching it wrongly quietly harms results."* Examples: the ingestion
thresholds, `intersection_tolerance`, `connection_threshold`, overpass/edge-filter
overrides. Guardrail: keep the **basic** set minimal-but-complete — if most fields end up
advanced, the disclosure has failed.

## Naming conventions (canonical reference for all schemas)

These rules apply across **every** Pydantic schema in the architecture (`ProjectConfig`, `DeploymentConfig`, `IndicatorSpec`, `Input`, `IndicatorResultRow`, `LoaderSpec`, `CuratedWriteBatch`, `ScenarioDelta`, `Run`, `Task`, `ReportSpec`, `RenderedArtifact`, …). Other docs reference this section rather than restating the rules.

### Field-level rules

- **snake_case** for every field name; matches Pydantic / Python / JSON-API convention specified in `17_API_DESIGN.md`. No camelCase, no PascalCase on fields.
- **Units suffixed in the field name**: `_m` for metres, `_s` for seconds, `_ms` for milliseconds, `_mb` for megabytes. Distance and time values are never unitless. Examples: `accessibility_distance_m`, `timeout_keep_alive_s`, `body_size_limit_mb`, `duration_ms`.
- **Plural for collections** (`slugs`, `authors`, `images`, `languages`, `scenarios`, `deltas`); singular for single-valued fields.
- **`_path`** for filesystem paths (typed as `Path`), **`_url`** for URLs (typed as `AnyUrl`), **`_id`** for UUIDs / catalog IDs, **`_slug`** for stable URL-safe string identifiers (lowercase, hyphens / underscores).
- **`_at`** for timestamps (typed as `datetime`, always RFC 3339 UTC): `created_at`, `started_at`, `completed_at`, `emitted_at`. Validity intervals use `_from` / `_to` (`valid_from`, `valid_to`) per SQL temporal convention.
- **Booleans as states**, readable as adjectives: `publication_ready`, `is_critical`, `is_immutable`, `interpolate_missing_stop_times`, `validate_as_cog`. Use `is_*` only when ambiguity helps.
- **No abbreviations**: `documentation` not `docs`, `aggregation` not `agg`, `description` not `desc`, `parameters` not `params` (in field names — `params` is fine as a local variable inside a kernel).
- **Don't repeat the parent name** in nested fields: `region.codename` not `region.region_codename`; `documentation.contact_email` not `documentation.documentation_contact_email`.
- **Nested rather than flat** when there is a natural grouping: `server.port` not `server_port`; `cors.allow_origins` not `cors_allow_origins`.

### Type rules

- **UUIDs** typed as `UUID`; serialised as the canonical 36-char hex string.
- **Timestamps** typed as `datetime`; always UTC; serialised as RFC 3339 (`2026-05-03T14:30:00Z`).
- **Closed enums via `Literal`** in Pydantic (not Python `Enum`); the catalog API exposes the allowed values for each enum so frontends and SDKs do not hardcode them.
- **Tagged unions** use `kind` as the discriminator field (not `type` — `type` collides with JSON Schema's `type` keyword and is visually noisy in Python). Examples: `Input.kind`, `ScenarioDelta.kind`, `RegionDefinition.kind`.
- **`preset`** (Pydantic) / **`preset_id`** (DB FK column) as the field name for references to catalog-shipped dataset presets (`catalog.dataset_preset.id`). User-facing schemas use the bare `preset`; database columns use the `_id` suffix per FK convention. Likewise, **`loader`** is the user-facing field for catalog-loader references (validated by slug); the `_slug` suffix is implementation detail and omitted at the user surface.
- **Pydantic strict mode** (`model_config = {"extra": "forbid"}`) on every schema. Unknown fields are an error, not silently ignored.

### Discriminator vocabulary across the architecture

Different concepts use different "kind"-like field names depending on context, but they're all `Literal` over closed enums:

| Field | Used in | Values |
|---|---|---|
| `kind` (generic discriminator) | `Input`, `ScenarioDelta`, `RegionDefinition`, `ProjectSources` sub-types, `LineageSettings` (transport — actually a `Literal` field, not a discriminator), … | per-union; documented at the use site |
| `relationship_kind` | `feature_relationship` table + `FeatureRelationshipRow` | `spatial_containment` \| `network_proximity` \| `euclidean_proximity` (closed enum, additively extensible) |
| `delta_kind` (DB column) / `kind` (schema) | `scenario_delta` table + `ScenarioDelta` | `feature_add` \| `feature_remove` \| `observation_override` \| `observation_remove` \| `relationship_add` \| `relationship_remove` |
| `task_kind` (DB column) / `kind` (schema) | `tasks` table + `Task` | `loader_step` \| `indicator_compute` \| `materialize` |
| `run_kind` (DB column) / `kind` (schema) | `runs` table + `Run` | `data_preparation` \| `partial_data_preparation` \| `indicator_computation` \| `report_generation` |
| `value_type` | `indicator_result` + `IndicatorResultRow` | `numeric` \| `integer` \| `boolean` \| `text` \| `categorical` \| `object` \| `array` |
| `output_kind` | `ReportSpec` | `pdf` \| `html` \| `png` \| `svg` \| `csv` \| `json` |
| `worker_profile` | `LoaderSpec`, `Task` | `io` \| `cpu` |
| `kind` (within `output_kind` etc.) | `Materializer.kind` | matches `output_kind` |

The `_kind` suffix on DB columns is the convention because there are multiple "kind" concepts in the same database (relationship_kind, delta_kind, task_kind, run_kind); a bare `kind` column would be ambiguous in cross-table SQL. In the API-facing Pydantic models, the sub-type's parent context disambiguates (a `Task.kind` is unambiguous in the typed Python API), so the bare `kind` is fine.

### Resolution at apply time

When the planner computes an apply (per `12_ORCHESTRATION.md`):

1. Schedule every catalog indicator the snapshot's sources can feed, minus `ProjectConfig.indicators.disabled` → the list of indicator slugs to run.
2. For each slug, look up its declaration in the app catalog (`indicator_definition` row).
3. Resolve parameters: start from the catalog default; merge the snapshot's per-project overrides (if any).
4. Resolve loader-config assets: start from the app's default asset (e.g. shipped `osm_destination_definitions.csv`); use a project-supplied override if present.
5. Build the run with fully-resolved parameters; the resolved values land in `indicator_result_set.parameters_json` so reproducibility is preserved.

The `input_fingerprint` (per `06_CANONICAL_DATA_MODEL.md`) hashes the *resolved* parameters, not the project's overrides plus catalog defaults separately. Two projects with different overrides but identical resolved parameters share the same fingerprint and the same cached results.

## Goals

- Let advanced users import, edit, version, and export YAML.
- Let most users configure projects through web forms generated from JSON Schema.
- Use one validation path for YAML, forms, API calls, and saved project settings.
- Persist the exact normalized config used for each run.
- Keep canonical loaded state, lineage, and results in the configured spatial storage backend. DuckDB is the v1 default.
- Make every project reproducible from config snapshots plus catalog lineage.

## Mental model

Config is desired state. The spatial storage backend records actual state.

```mermaid
flowchart TD
    yaml["YAML file<br/>import/export"] --> model["Typed project config model"]
    web["Web form<br/>generated from JSON Schema"] --> model
    editor["Web YAML editor"] --> model

    model --> validate["Validate + normalize"]
    validate --> current["Current project intent"]
    current --> snapshot["Immutable config snapshot"]
    snapshot --> run["Run / ingestion / job"]
    run --> catalog["Project spatial catalog<br/>sources, assets, ingestion runs"]
    catalog --> curated["Curated state<br/>features, observations, results"]

    curated --> status["UI actual-state views"]
    current --> export["Export YAML"]
```

The YAML file can recreate desired project intent. It cannot, by itself, prove which files were downloaded, which transformations succeeded, which observations were written, or which indicator results depend on which source. Those facts are catalog and lineage state.

## Configuration surfaces

GHSCI supports three equivalent editing surfaces:

1. Web forms generated from JSON Schema.
2. YAML import/export.
3. Web YAML editor for power users.

All three must use the same validation and normalization pipeline:

```text
raw input -> typed model -> JSON Schema/Pydantic validation -> normalized config -> snapshot
```

No code path should accept a project config that cannot pass this shared pipeline.

## Project config model

The project config model describes intent:

- Region definition.
- Desired source configuration for population, OSM, POIs, networks, and sample points.
- Indicator selection and parameters.
- Processing preferences.
- Optional display defaults.

The project config model's `scenarios` section is **active in v1**: declared scenarios create `catalog.scenario` rows on save; declared deltas append to `curated.scenario_delta`; applying with a scenario flows `scenario_id` through every task and indicator result_set. See `14_SCENARIO_ARCHITECTURE.md` for the data model and `ScenarioDeclaration` schema above for the snapshot shape.

The project config model does not store:

- Ingestion-run status.
- File asset lineage.
- Curated feature or observation rows.
- Indicator result rows.
- Job logs.
- Downloaded file paths except where the user explicitly chose a source file.

## JSON Schema

JSON Schema is the UI contract for generated forms.

Rules:

- JSON Schema is **generated** from the typed config model (Pydantic v2), never hand-authored. This mirrors the indicator IDL rule (see `08_INDICATOR_AUTHORING.md`, "Indicator IDL: Pydantic v2 is the single source of truth").
- Form widgets should not invent fields that the typed model does not accept.
- Schema defaults are UI conveniences; they become real only after validation and normalization.
- Discriminated unions must represent source choices clearly, for example `population.kind = service | file` (the `kind` discriminator is the canonical naming convention; see "Naming conventions" above).
- Schema descriptions should explain user intent, not internal table behavior.

## YAML

YAML is an import/export representation of the project config model.

Rules:

- Exported YAML is normalized and stable.
- Exported YAML should be suitable for version control.
- Comments may help humans but must not be required for correctness.
- Imported YAML must validate through the same typed model as web forms.
- YAML import updates current project intent, but does not automatically prove that canonical data has been loaded.

## Draft vs snapshot

A project's config is authored **incrementally** — one settings section at a time (general + region first; population, OSM, indicators in later iterations). It must therefore be persistable while still **partial/incomplete**. Two tiers make this safe:

- **Draft** — `projects.draft_config_json` (global DB). The mutable, possibly-incomplete config the user is editing. Written by the repository's `save_draft` and the `PUT /api/v1/projects/{id}/draft` endpoint **permissively**: the body is an arbitrary config object stored verbatim, with **no full `ProjectConfig` validation** — only the identity (`name`/`codename`) needed for the `projects` row is required. This is the autosave target for the web authoring UI, which holds the whole config and ships it on each change (whole-document PUT; see `17_API_DESIGN.md` for the deferred JSON-Merge-Patch upgrade).
- **Snapshot** — `project_config_snapshot` (immutable). Created only at **apply**, where the draft is validated as a *complete* `ProjectConfig` and frozen for reproducible execution.

So **completeness is enforced only at apply**, never during authoring — mirroring Terraform `plan/apply`, Kubernetes desired-spec vs admission, and CMS draft-vs-publish. A project may sit indefinitely as a region-only draft; apply is what demands the rest.

### Schema evolution & bundled examples

`ProjectConfig` is `extra="forbid"`: **unknown fields are an error, not silently ignored**. The one healing layer is `settings/draft.py::normalize_draft`, applied at the draft/snapshot **read boundary**: a tiny, explicit list of known-shape migrations (obsolete-key drops, and the population→`aggregation` grid-knob move) so existing projects self-heal across those specific changes — everything else still fails loudly, and stored bytes are never rewritten. There is no general compat shim: an unknown or malformed field remains an error by design.

To keep that posture from breaking the **bundled examples**, an example's definition is **not** a persisted artifact that can go stale. It is a **single backend-owned typed factory** — `ghsci.settings.examples.las_palmas_template()` — and every form of the example is built from it ([`21_MULTI_USER.md`](21_MULTI_USER.md) §6.4): the template catalog serves it, the startup reconcile heals the server-seeded fixture back to it on every boot, and each new account's copy starts from it (after which the copy is the user's own project and is not healed). The second built-in example, `las_palmas_2025_reference_template()` (legacy GHSCI 4.16's own Las Palmas inputs, each pinned by SHA-256 in a `package://ghsci.loaders.data/<name>@sha256:<digest>` locator that refuses other bytes), is seeded, healed and copied the same way; it is not in the template catalog. Because the factory returns a real `ProjectConfig`, an example is **current-schema by construction**: a removed field would fail to construct in CI, not silently ship a broken example. This replaced a duplicated frontend TypeScript copy that drifted from the Pydantic schema (it left a removed `open_space` section in persisted example drafts).

**Deferred:** a real config **schema-versioning + migration** capability (a `schema_version` + ordered migrations applied in the normalization stage) is the correct way to let *real users'* configs survive schema changes. It is intentionally **not** built in v1 — there are no real users yet, and it would be premature machinery. Add it when configs must outlive schema changes.

## Applying configuration

Saving and applying config are related but distinct.

**Saving a draft** (`PUT …/draft`):

- Stores the work-in-progress config **as-is** (permissive — may be incomplete).
- Keeps the `projects` identity row in sync (`name`/`codename`) so the selector shows a live label.
- Does not validate completeness, normalize, download, ingest, or recompute.

**Saving intent** (`POST /projects/{id}`):

- Validates a **complete** `ProjectConfig` and upserts project identity. (Distinct from the draft path; the web UI autosaves via the draft path.)

**Starting data preparation** (`POST …/workflow-runs`):

- Validates the config as complete, then creates an immutable config snapshot.
- Compares desired sources against catalog state.
- Starts required ingestion or recomputation work.
- Records all actual work in the project spatial storage backend.

This separation lets a user author a project incrementally and safely before running expensive or network-dependent tasks.

## Config snapshots

Every ingestion run and indicator run must reference the exact normalized config snapshot used to create it.

Snapshot fields:

- `id`
- `project_id`
- `config_version`
- `config_hash`
- `config_json` (raw user intent)
- `resolved_sources_json` (every `SourceSelection` resolved against the catalog and frozen — see "Resolution rule" above)
- `code_version` (`<git-sha-short>[-dirty]/<package-version>` of the validating process)
- `created_at`
- `created_by`
- `source` such as `web_form`, `yaml_import`, `api`, or `cli`

Snapshots are immutable. A later edit creates a new snapshot.

## Reproducibility

A reproducible run requires:

- The normalized config snapshot.
- Source catalog rows.
- File asset records.
- Ingestion-run records.
- Code version.
- Indicator parameters and dependency metadata.
- Optional file artifacts where the source cannot be re-downloaded.

The UI should show both:

- Desired configuration from the current project intent.
- Actual loaded state from catalog, curated, and serving views.

## Drift and status

The system should detect when desired config and actual loaded state diverge.

Examples:

- YAML now requests population year 2020, but the project DB only has 2015 population observations.
- Region bounds changed after grid features were generated.
- Indicator parameters changed after results were computed.

The architecture should represent this as status, not silent mutation:

- `not_loaded`
- `loaded`
- `stale`
- `running`
- `failed`

Status is derived from config snapshots and storage lineage, not from YAML alone.
