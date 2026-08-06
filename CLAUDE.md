# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

GHSCI (Global Healthy and Sustainable City Indicators) is a 2025+ rebuild of the urban-indicator analysis tool used by the Global Observatory of Healthy and Sustainable Cities. **The legacy v0 codebase has been deleted.** The repo is a working v2 implementation at roughly the **M9–M10 milestone** (numbering per the original roadmap): a full FastAPI service, durable orchestrator with SSE event streams, lineage emission, and a complete indicator catalog. Population, network, and grid pipelines run end-to-end through the resolver.

## Architecture (read first)

The full target architecture lives in [`docs/architecture/`](docs/architecture/) — 20 numbered docs read in order, plus working references:

1. `01_TERMINOLOGY.md` — shared vocabulary
2. `02_DATABASE_ARCHITECTURE.md` — global orchestration DB + per-project spatial DB; **DuckDB (pinned `1.5.5`) with spatial extension**. Note: ADR 0003 superseded the *global* orchestration DuckDB and its `runs`/`tasks` tables with a **SQLite control plane** (`src/ghsci/storage/sqlite/`, tables `workflow_runs` / `phase_runs` / `task_runs` / `incidents`). The per-project spatial DB is still DuckDB.
3. `03_STORAGE_ABSTRACTION.md` — repository ports + adapter pattern
4. `04_CONFIGURATION_MANAGEMENT.md` — `ProjectConfig` (Layer B) + `DeploymentConfig` (Layer A); `SourceSelection` + `DatasetMetadata` + `dataset_preset` model
5. `05_DATA_PIPELINE.md` — Raw / Standardized / Curated / Serving zones; loader contract; tooling
6. `06_CANONICAL_DATA_MODEL.md` — minimum v1 tables; performance budgets
7. `07_INDICATOR_ARCHITECTURE.md` — hub doc for the indicator subsystem
8. `08_INDICATOR_AUTHORING.md` — Pydantic IDL contract for `@indicator`
9. `09_INDICATOR_LIFECYCLE.md` — catalog sync + validation surfaces
10. `10_INDICATOR_EXECUTION.md` — planner / worker / kernel
11. `11_INDICATOR_CATALOG.md` — indicator methodology (roster lives in the registry, not the doc)
12. `12_ORCHESTRATION.md` — runs + tasks + DAG; SSE; cross-DB transaction policy
13. `13_REPORTS.md` — `@report` decorator + multilingual rendering
14. `14_SCENARIO_ARCHITECTURE.md` — scenarios; overlay model
15. `15_TESTING.md` — six-tier test pyramid; mandatory floor = Tiers 1+2+3
16. `16_SECURITY_AND_DEPLOYMENT.md` — single-tenant single-machine v1
17. `17_API_DESIGN.md` — RFC 9457 errors, idempotency, SSE, `/catalog/enums`
18. `18_FRONTEND_ARCHITECTURE.md` — SvelteKit + Svelte 5 runes; PMTiles + MapLibre
19. `19_POPULATION_VERTICAL_SLICE.md` — first end-to-end workflow
20. `20_MIGRATION_STRATEGY.md` — phased rollout

Plus working references:
- `LOADER_CONFIGURATION.md` — single-page reference for every loader's knobs, modern-vs-legacy recipes, slug-to-config mapping
- `specs/loaders/` — per-loader normative specification documents (one `<integration_role>.md` per builtin loader); `specs/README.md` + `specs/SPEC_TEMPLATE.md` define the format and the spec-parity discipline
- `v2/` — **cloud multi-tenant SaaS** architecture + roadmap (the *additive* P0–P6 track that layers a Postgres/PostGIS cloud edition over the current DuckDB build; the numbered docs 01–20 stay frozen). Note: "the cloud edition" is distinct from the numbered docs' pre-existing "v2 note" / "deferred to v2" usage, which mean *next-phase DuckDB* features.

## Implementation posture (binding)

1. **Greenfield structure, ported algorithms.** Modules and contracts are written fresh. Algorithm content (OSM tag rules, accessibility math, indicator formulas) is ported from legacy git history at milestone-time and validated against the legacy reference checkout.
2. **No parallel-run / no backward compatibility.** The legacy v0 code has been fully deleted; nothing legacy ships in `main`. When duplication is needed (e.g., two ways to compute a metric), the architecture's "different formula → different slug" rule applies.
3. **Tests with the code, not after.** Tier 1+2+3 are mandatory in the same PR as features (per `15_TESTING.md`). Tier 4+5 gate releases.
4. **Codex adversarial-review loop.** Substantial changes go through `/codex:adversarial-review`; findings are addressed before merge with regression tests.
5. **Loader specifications stay in sync with code.** Every builtin loader has a normative specification at `docs/architecture/specs/loaders/<integration_role>.md` (template + discipline in `docs/architecture/specs/README.md`). Changing a loader's role, upstreams, parameters, produced types, or expectations requires updating its spec **in the same PR**; `tests/unit/test_loader_spec_parity.py` enforces it (CI fails on drift). Adding a loader requires a new spec file copied from `docs/architecture/specs/SPEC_TEMPLATE.md`.

## Common commands

### Backend (Python 3.12+; DuckDB ≥ 1.5.0)

```bash
make install-dev      # = pip install -e .[test]

# Tests
make test-fast        # Tier 1+2+3 against an ephemeral temp-file DuckDB (every-commit)
make test-pre-merge   # + Tier 4 (pre-merge)
make test-all         # + Tier 5 (nightly / release)

# Per-tier:
make test-decorator   # Tier 1
make test-unit        # Tier 2
make test-contract    # Tier 3 (DuckDB only; ephemeral temp-file backend)
make test-integration # Tier 4
make test-e2e         # Tier 5

# Single test:
pytest tests/unit/test_canary.py::test_pydantic_strict_mode_available -v

# Quality gates:
make lint             # ruff check + ruff format --check
make type-check       # mypy --strict

# Run the dev stack locally (API with auto-reload + Vite on :5180):
make dev              # = uvicorn ghsci.api:create_app_from_deployment --factory --reload
                      # (create_app takes a backend; create_app_from_deployment is the
                      #  zero-arg factory uvicorn --factory needs)
```

### Frontend (SvelteKit, in `svelte/`)

Client-only SPA (`ssr = false`), built with `adapter-static` and served by
FastAPI — there is no Node server at runtime. Node is a build tool.

```bash
cd svelte
npm install
npm run dev          # vite dev server on :5180, proxies /api to :8000
npm run check        # svelte-check
npm run lint         # prettier --check + eslint
npm run build        # -> build/ (flat, with index.html and .gz/.br siblings)
```

To serve the built app, point the API at it:

```bash
make run             # or: GHSCI_SERVER__FRONTEND_DIR=svelte/build uvicorn ...
```

Two things about this build that are easy to break silently:

- `fallback: 'index.html'` is what makes deep links work. Remove it and the
  build still succeeds; every non-root URL 404s in production instead.
- `precompress: true` is explicit because `adapter-static` defaults it **off**
  where `adapter-node` defaulted it on. Drop it and every cold load ships
  2954 KiB instead of 885 KiB, with nothing failing. CI asserts both.

### Style / typing

`pyproject.toml` configures `ruff` (lint + format; line-length 88, py312) and `mypy --strict`. Pre-commit runs ruff via `.pre-commit-config.yaml`.

## Architecture (big picture)

### Fixed design constraints

- **DuckDB-first in v1**, with PostgreSQL/PostGIS as a forward constraint: application code depends on **repository interfaces** (per `03_STORAGE_ABSTRACTION.md`), never on DuckDB SQL directly.
- **DuckDB ≥ 1.5.0 with spatial extension mandatory** (per `02_DATABASE_ARCHITECTURE.md`). The `StorageManager` loads `INSTALL spatial; LOAD spatial;` on every connection.
- **Two database tiers**: a global orchestration DuckDB (projects, immutable config snapshots, runs, tasks) and a per-project spatial DuckDB (sources, ingestion runs, features, observations, indicator results, scenarios, reports).
- **Cross-DB references are application-level, not DB-enforced FKs.** Commit-order policy + startup reconciliation per `02_DATABASE_ARCHITECTURE.md` "Cross-DB references and transaction policy".
- **Config is a typed first-class interface**: `ProjectConfig` (user intent) + `DeploymentConfig` (operator knobs); both Pydantic v2 strict mode (`extra="forbid"`).
- **Raw / Standardized / Curated / Serving** is the canonical four-zone medallion (geospatial-native naming).
- **Python decorators are the indicator/loader/report authoring interface** and stay that way.
- **Run-level OpenLineage by default**; per-task gated on `DeploymentConfig.lineage.emit_per_task=true`.

### Source layout (`src/ghsci/`) — current state

```
src/ghsci/
├── __init__.py
├── api/                       # FastAPI service (routes, middleware, idempotency)
│   ├── routes/                # projects, runs, catalog, compare, config
│   └── middleware/
├── caching.py                 # durable-cache helpers (see CACHING.md)
├── catalog/                   # source/preset catalogs
├── code_version.py            # build/version stamping for lineage
├── geocoding/                 # place-name → AOI resolution
├── indicators/                # @indicator decorator, registry, builtin kernels
│   └── builtins/              # @indicator builtins: legacy + modern slugs, incl. accessibility producers
├── loaders/                   # @source_loader, runner, DAG resolver
│   ├── builtins/              # RegionLoader, RasterGridLoader, NetworkLoader, OsmLoader, GtfsLoader, OpenSpaceLoader, PoiLoader, SamplePointLoader
│   ├── data/                  # bundled reference data
│   └── taxonomies/
├── migrations/v1/             # SQL migrations, split by tier:
│   ├── global/                #   global orchestration DB (0001..0003)
│   └── project/               #   per-project spatial DB (0001..0010)
├── orchestration/             # Orchestrator, DAG builder, resolver, SSE bus
├── roi/                       # region-of-interest helpers
├── settings/                  # ProjectConfig, DeploymentConfig, SourceSelection
├── storage/                   # repository interfaces + duckdb adapter (single v1 backend)
│   ├── duckdb/
│   └── interfaces/
├── testing/                   # public test surface (factories, assertions)
└── uploads.py                 # user file-upload handling
```

## Key working pieces (verified, not aspirational)

### Loaders
- **RegionLoader**: bbox or file-based polygon (`kind="bounds"`/`"file"`); optional `urban_clip` for legacy-equivalent intersection
- **RasterGridLoader**: vectorise raster pixels into grid_cell features. Configurable `pixel_inclusion`, `min_intersection_pct`, `min_value_threshold`, `round_value`, `nodata_policy`, `validate_as_cog`. The default population loader. **Mode A** = uploaded `source_path`; **Mode B** = `fetch` spec → auto-download the population raster for the AOI (WorldPop per-country 100 m, or GHSL GHS-POP 3-arcsec tiles) via `resolve_runtime_params` (`_population_fetch.py`). Presets: `ghs_pop_2023a` (upload), `worldpop_r2025a`, `ghsl_ghs_pop_r2023a`.
- **NetworkLoader**: pyrosm + osmnx pedestrian network; `apply_osmnx_simplify` knob
- **OsmLoader / OpenSpaceLoader / PoiLoader / GtfsLoader / SamplePointLoader**: domain-specific loaders that produce the curated map-layer features (network, sample_point, poi, open_space, pt_stop) the accessibility *indicators* consume. The accessibility computation itself (the multi-source Dijkstra distances + neighbourhood densities) is **not a loader** — it runs as scalar `direct` indicators (see Indicators below).

See `docs/architecture/LOADER_CONFIGURATION.md` for the single-page configuration reference, and `docs/architecture/specs/loaders/<integration_role>.md` for each loader's normative specification (kept in sync with code by `tests/unit/test_loader_spec_parity.py`).

### Indicators
**Authoring is one self-contained file.** An indicator is a single `@indicator(...)`-decorated function in `indicators/builtins/`: the decorator declares metadata + `inputs` (`FeatureInput` / `ObservationInput` / `IndicatorResultInput`) and **auto-registers the slug** — no registry edit, no storage code. The kernel is pure — it takes `(ctx, inputs, params)`, the worker resolves all inputs, and it yields `IndicatorResultRow`s. See `08_INDICATOR_AUTHORING.md` + `10_INDICATOR_EXECUTION.md`; `population_per_sqkm.py` is the reference example. Most (`computation_kind="direct"`) are this simple; `composite` slugs read upstream results via `IndicatorResultInput`, and the accessibility producers add a network Dijkstra. **A second way to compute an existing metric is authored as a separate slug, not a parameter flip on the existing one** (the "different formula → different slug" rule).

- **Accessibility metrics are scalar `direct` indicators** (`indicators/builtins/accessibility.py`), not a loader. The per-sample-point network distance to nearest destination (8 `sp_distance_<x>_m` producers) and neighbourhood densities (`sp_local_nh_avg_pop_density`, `sp_local_nh_avg_intersection_density`) read `FeatureInput("network"/"sample_point"/destination)` + `ObservationInput("population_total")`, rebuild the routable graph from the network sentinel, and run the rustworkx Dijkstra (ported verbatim from the former `AccessibilityLoader`). The Family-1 `sp_access_<x>_score` indicators became `composite` consumers reading the distance producer via `IndicatorResultInput`. This keeps ingest lightweight — the ~13-minute Dijkstra runs only in the compute run, not on every apply.
- **Per-project indicator params** flow through a config→indicator channel (the indicator analogue of loaders' `params_by_role`): `resolve_indicator_run_args` returns `params_by_slug` via `indicator_params_by_slug` (`indicators/config.py` — validates per-slug `indicators.overrides` against each indicator's parameters model), the orchestrator threads it into `worker.run_indicator(parameters_json=…)`. One thematic seed: `street_network.intersection_count_tolerance_m` is seeded into every schedulable slug whose parameters model declares that field (density producers + intersection covariates); an explicit `indicators.overrides` entry wins.

### Orchestration & API
- Resolver maps `ProjectConfig` → loader chain + sources + params per integration_role
- **OSM is a mandatory source** (`ProjectSources.osm` is required — there is no population-only mode), so every apply resolves the OSM feature chain `[RegionLoader, RasterGridLoader, OsmLoader, NetworkLoader, SamplePointLoader, PoiLoader, OpenSpaceLoader]`, plus `GtfsLoader` (appended) when `sources.gtfs` is non-empty. The accessibility Dijkstra/density is no longer in this chain — it runs as `direct` indicators in the compute run.
- **Ingest and indicator computation are separate pipelines.** Apply runs (kind=`data_preparation`, renamed from `apply` by migration `0009_professional_run_kind_names.sql`) are **ingest-only** — the loader chain, zero indicator tasks; launched by the reconciler behind the single Run analysis command. Indicators run as a `kind="indicator_computation"` run (formerly `indicator_only`) via `POST /projects/{id}/indicators/run` (the Analysis workspace's Run analysis action, via `POST /projects/{id}/analysis/run`): it references the last successful ingest's snapshot (no new snapshot), and `resolve_indicator_run_args` selects schedulable slugs by probing **prior project state** (features/observations/result-sets) — the accessibility producers + their downstream scores schedule after a full OSM-chain ingest. The layers manifest's `data_state` is kind-filtered to `apply` runs, so a failed indicator run never flips Explore to "failed".
- Orchestrator runs the DAG sequentially with cross-DB transaction policy
- SSE event stream for progress; cancellation; resume after orphaned runs
- API endpoints for project list/save, **draft save+get**, apply (ingest), indicator run + listing, raw-data assets inventory, runs, tasks, events, cancel, catalog enums (there is **no** scenario/compare/report endpoint yet — 0 of 50 OpenAPI paths)
- **Config authoring is a draft → snapshot model.** The web UI autosaves a *partial, permissive* draft (`projects.draft_config_json`, written by `save_draft` / `PUT /projects/{id}/draft` — no full `ProjectConfig` validation); completeness is enforced only at apply, which freezes an immutable `project_config_snapshot`. The runes `projectStore` holds the current project, hydrates from `GET …/draft`, and resumes via a `localStorage` id pointer. See `04_CONFIGURATION_MANAGEMENT.md` "Draft vs snapshot".

## Notes / gotchas

- **Multi-statement DuckDB writes use `transactions.atomic()`.** Every adapter method that mutates state across more than one SQL statement (retire-then-insert; catalog deletes + bulk inserts; indicator results + per-feature rows) wraps the whole sequence in `with atomic(self._con):`. Ad-hoc inline `BEGIN`/`COMMIT` is not allowed — `src/ghsci/storage/duckdb/transactions.py` is the single audit point, and the DuckDB adapter is the single v1 persistence implementation (the in-memory adapter was removed — see `docs/adr/0001-eliminate-in-memory-storage-adapter.md`). `atomic()` is reentrant: nested calls on the same connection yield without opening a new transaction (the outermost block owns COMMIT/ROLLBACK).
- **Transitive containment relationships have NO materialized closure table — they recompute on read.** `list_descendants_of`/`list_ancestors_of` recompute by walking the base `curated.feature_relationship` edges: a recursive CTE in the duckdb adapter (the shared `storage/_closure_read.bfs_closure` helper still backs the scenario overlay's in-memory delta walk). Cycle prevention on write walks the same base edges (`assert_acyclic_containment`); the per-kind validators are shared (`storage/_relationship_validation`). The old `feature_relationship_closure` table + its parallel maintenance were removed (depth ≤ 2 single-city hierarchies, zero production readers — see `docs/ARCH_REMEDIATION_PLAN_2026-06-14.md` P1-03'). With one adapter, the recursive CTE stands alone — the contract tests verify the recompute-on-read reads (the old cross-adapter test net was removed with the in-memory adapter; see `docs/adr/0001-eliminate-in-memory-storage-adapter.md`).
- **FK integrity for `indicator_result.feature_id` is application-layer.** The SQL FK was dropped in migration 0006 because DuckDB v1.x blocks UPDATEs on FK-referenced parents. `IndicatorResultRepository.write_indicator_results` validates every `feature_id` against `curated.feature` inside the same `atomic()` block, raising `NotFoundError` on missing. Future adapters that drop FKs for the same DuckDB-limitation reason must replicate this pattern.
- **Same dropped-FK pattern applies to `feature_relationship.{parent,child}_feature_id`** (migration 0003). Integrity is enforced by `FeatureRelationshipRepository.bulk_upsert_current_relationships` accepting only valid feature ids.
- **Lint rule `TID251`** rejects `import duckdb` outside `src/ghsci/storage/duckdb/` (per `03_STORAGE_ABSTRACTION.md`).
- **General-purpose loaders need per-instance produced_observation_keys.** Static `LoaderSpec.produces_observation_keys` is not enough for loaders like `RasterGridLoader` whose attribute_key is configurable. The planner's `_resolve_schedulable_indicator_slugs` accepts `params_by_role` and merges per-instance `attribute_key` into the produced-keys set (clause *a* of the planner contract). Since the ingest/indicator run split, the production path (`resolve_indicator_run_args`) calls it with `loader_classes=[]` and relies on clause *b* — probing the **actual** observations a prior ingest wrote — so the silent-loss failure mode is now "indicator run schedules nothing after a valid ingest" (guarded by `test_indicator_run_schedules_population_per_sqkm_after_ingest`).
- **Pixel ids in `RasterGridLoader` are raster-global, not window-local.** `record_ref = "px_{row_off+r}_{col_off+c}"`. Without the offset, the same physical pixel gets a new UUID5 every time the region polygon shifts, breaking deterministic-replay semantics that scenarios depend on. The `metric_regular` fishnet is the same idea one level up: its lattice is anchored to the **fixed numeric origin `(0, 0)` of `grid_crs`**, so `mr_{row}_{col}` depends only on `grid_crs` + `grid_size_m` — invariant to the buffer *and* to a region revision. (It used to be snapped to the region's own bounds, which renumbered every cell whenever the buffer moved.)
- **Editing an applied migration in place invalidates every existing project DB.** The
  clean-break rule ("existing projects may be recreated and reingested") has a second-order
  cost: `MigrationRunner` records each migration's checksum in the project DB's `_migration`
  ledger and *refuses to open* a DB whose ledger disagrees with the files on disk
  (`MigrationChecksumMismatch`). Every route that opens a project backend then 500s —
  including `GET /projects/{id}/layers`, i.e. the whole Analysis workspace. Recovery is to delete
  `data/projects/<project_id>/` and let it be recreated; `data/artifacts`, `data/staging` and
  `data/cache` are input-addressed and must NOT be wiped (they hold the OSM extract, the
  network graph and the population raster, so the re-apply re-downloads nothing).
  **This applies to the deployed instance too** — a migration edited in place needs the same
  wipe as a release step, or the live app 500s on merge.
- **A new *required-by-default* loader param breaks existing drafts, not just new ones.**
  `nodata_policy` defaults to `"error"` on purpose, so any project whose population raster has
  NoData inside the analysis region now fails to apply until its config says what that NoData
  means. Existing drafts predate the field. The built-in example self-heals via
  `reconcile_builtin_examples` (`api/builtin_examples.py`) — but that is gated on
  `DeploymentConfig.executor.seed_builtin_examples`, which is **False in dev**, so a local
  example draft does NOT heal on restart and must be re-PUT. Any *user* project needs the field
  added by hand.
- **Boundary population is fractional, not a threshold — and `population_total` is always the FULL cell.** Every `grid_cell` carries a geodesic `analysis_region_overlap_fraction` (vs the unbuffered `project_region`), and regional quantities weight by `population_total × fraction`. There is no membership threshold: the old rule admitted a cell at ≥10 % overlap and dropped it below, so a cell 9.9 % inside contributed *nothing* and one 10.1 % inside contributed *everything*. Three invariants hold this together, and each has bitten:
  - `population_total` is never boundary-adjusted, under **either** `grid_method`. `metric_regular` used to clip the cell's value to the acquisition polygon while emitting the complete cell geometry, which made the value depend on `buffer_m` — and with `buffer_m=0` it arrived already discounted, so coverage weighting would have discounted it *twice*. Grid-grain `population_per_sqkm` divides by the **full** cell's area, so it was wrong too.
  - The weight is **resolved at compute time, never materialised**. A stored `population × fraction` observation would go stale the moment a scenario overrode the population or swapped a cell. The multiplier reaches the aggregation via `IndicatorResultInput(weight_multiplier_input=…)` → a sibling `FeatureAttributeInput` (`indicators/_weights.py` is the single reference for the rules; the DuckDB pushdown and the scenario-path Python must both obey them, and a test asserts they agree exactly).
  - The multiplier alias is **skipped** during input resolution (the aggregation consumes it), so it does *not* reach the fingerprint on its own. It rides on the owning input's `_ResolvedInput.weight_multipliers` sidecar — without which, changing only an overlap fraction would leave every population-weighted regional result frozen at its old value.
- **`nodata_policy` is a property of the source *product*, not a default you can inherit.** NoData may mean ocean/outside-model-coverage (no people) or missing data (unknown people), and the loader refuses to guess: the default is `"error"`. The shipped population presets declare `"zero"` with the product's documentation cited; a preset-less source (like the Las Palmas example) must say so itself. Under `"zero"` and `"missing"` the cell is still **emitted with its containment edge** — dropping it is not equivalent to a zero-population cell, since a dropped cell also vanishes from the choropleth, the region's containment descendants, and the grid-grain density results. NoData with *zero* analysis overlap (the ocean around a coastal city) is simply skipped, never an error.
- **A cell inside the analysis region that outruns the raster fails ingestion.** Not a `quality_flag` — a flagged short count still gets summed by every consumer that doesn't explicitly filter it, biasing the regional total silently downward. The `metric_regular` read window is therefore derived from the complete candidate-cell extent (clamped to the raster), so every pixel that can contribute to a cell is read.
- **Loaders that read external files implement `source_fingerprint`.** Without it, the runner falls back to params/upstream-id identity for the idempotency key — a re-apply after the source bytes change at the same path could reuse a stale ingestion_run id and silently mutate canonical rows under wrong lineage.
- **Durable artifact cache is two-tier and INPUT-addressed** (`loaders/_artifact_cache.py`; see `CACHING.md`). The runner re-runs each loader's data path on every apply (reuse governs ingestion-run *status*, not execution), so caching of expensive files lives **inside** loaders via `get_or_build(landing, members, build, force=ctx.force_refresh)` — hit returns without building; miss builds into staging then atomically promotes. **Rule: key on inputs, never on output bytes** (a content-addressed output forces a rebuild every apply just to recompute the key).
  - **Tier 1** = source downloads → cross-project `ctx.cache_dir/<ns>`, keyed by source identity (OSM extract by `extract_id`+md5; population raster). Cached: OSM download+parse, network graph, GTFS stats.
  - **Tier 2** = derived computations → per-project `ctx.artifact_dir/<ns>`, keyed by `ctx.input_fingerprint` (the runner idempotency material). Network writes a `meta.json` so a hit emits the sentinel without rebuilding.
  - `LoaderContext` carries `cache_dir`/`artifact_dir`/`input_fingerprint`/`force_refresh`; absent durable roots fall back to scratch (recompute, never fail).
  - **Cache bust:** `POST /apply?refresh=true` (`ctx.force_refresh`; UI "Refresh sources" (one name, on Data and in the Analysis run menu)) opens a fresh ingestion_run (idempotency key salted with the run id) and rebuilds every artifact incl. population `force_refetch` — pulls the latest Overpass/Geofabrik snapshot. `force_refresh` is operational, never in the config snapshot.
  - Accessibility is a `direct` indicator, not an ingest loader, so its reuse is governed by the **indicator result-set fingerprint** (re-ingest → new `ingestion_run_id` → new fingerprint → recompute), not this cache. The producers' shared graph load is memoized at `ghsci.spatial.network_io._build_graph_cached` (bounded LRU) so the ~10 sibling producers in one compute run rebuild the osmnx graph once.
- **Population auto-fetch (`RasterGridLoader` Mode B) downloads into a local clip, then reuses the upload path.** `resolve_runtime_params` runs before `source_fingerprint`: it derives the AOI from the (unbuffered) region, downloads via `_population_fetch.fetch_population_raster`, and injects `source_path` — so the *existing* byte-hash fingerprint over the local clip works unchanged (**no Mode-B fingerprint needed**). Wiring rules and provider traps:
  - Every key the resolver injects (`fetch_cache_dir` via the `resolve_apply_args` kwarg threaded from the route, `fetch_country_alpha2`, `year` from `target_year`) **must be a declared `RasterGridLoaderParams` field** — `derive` re-validates `ctx.params` under `extra="forbid"`.
  - The apply path builds `pop_params` from `resolve_source_selection(...)` so a preset's `default_params.fetch` is merged (a preset-only source would otherwise arrive empty).
  - **WorldPop trap:** the server ignores HTTP Range requests (a `Range` GET returns the whole file), so `/vsicurl` windowed reads are impossible — the per-country file (~90 MB) is downloaded once and windowed locally. R2025A 100 m is constrained-only; unconstrained falls back to the 2000–2020 product.
  - **GHSL GHS-POP trap:** 3-arcsec WGS84 is a sparse global grid of 10°×10° ZIP tiles (`…_R{row}_C{col}.zip`, NW anchor lon `-180.01` / lat `89.1`); ocean tiles 404 (skip), land tiles are mosaicked + clipped.
  - Both providers are content-addressed in `cache.dir/population`.
- **Loader-failure handling is dependency-aware.** A failed/skipped loader only skips its *transitive dependents* (by `upstream_loaders` ∩ `failed_roles` in the orchestrator), so an independent loader failure does not nuke unrelated ready siblings (e.g. a `gtfs` failure must not skip `raster_grid`). `topological_order` builds the chain as the closure over **required** `upstream_loaders` only and never auto-pulls absent roles from the global registry — the resolver owns which optional sources (e.g. GTFS) a project includes by putting the producing loader in the apply's loader set or leaving it out. (There is no `optional_upstream_loaders` mechanism: it was removed as unused dead code once accessibility became an indicator and `GtfsLoader` an independent feature producer.)
- **`sample_point` features are stored in the network's metric CRS, not EPSG:4326.** Every other `curated.feature` layer (region, grid_cell, poi, open_space) is canonical EPSG:4326, but `SamplePointLoader` emits points in the network's `target_crs` (they're generated by walking the projected network and consumed by the accessibility indicators in that same metric space — see `sample_point.py` "Sample points inherit that CRS"). So map read paths (`read_layer_tile`, `list_current_features_geojson` in `storage/duckdb/feature.py`) must resolve the per-layer storage CRS via `_layer_geometry_crs` (which reads the network sentinel's `target_crs` for `sample_point`) and transform FROM it. Hardcoding `ST_Transform(..., 'EPSG:4326', ...)` for `sample_point` makes the UTM-metres-vs-4326-tile-envelope intersect match nothing → every sample_point tile silently 204s (features exist but never render). Any NEW reader of `sample_point` geometry must transform from this CRS, not assume 4326. The accessibility distance/density indicators read `sample_point` via `FeatureInput` and consume it as metric (no reproject); destinations (poi/open_space/pt_stop) + grid_cell are canonical 4326 and reprojected into the network CRS inside the kernel.
- **The accessibility neighbourhood densities keep using the FULL `population_total`, un-weighted by coverage.** They describe network neighbourhoods around sample points, deliberately supported by buffered data — they are not regional aggregates, and clipping their inputs to the analysis region would reintroduce the edge effect the buffer exists to remove. Only *regional* quantities (`pop_per_sqkm`, the 13 `pop_*` rollups) coverage-weight. Same for grid-grain `population_per_sqkm`: cell density is a property of the whole cell.
- **The accessibility density indicators read the canonical `population_total` observation key** (matching `population_per_sqkm`). The former loader's configurable `pop_attribute_key` / year-suffix fallback is gone: curated population is `population_total`, so the density producers' `ObservationInput(attribute_key="population_total", feature_type_slug="grid_cell")` is fixed. An operator who overrides RasterGridLoader's `attribute_key` would break `population_per_sqkm` too — `population_total` is the v1 curated population contract.
- **Full-chain apply runs are slow.** The loader chain alone is ~15 min on a city-sized region (thousands of cells × destination categories × multi-source Dijkstra), and the full indicator sweep against DuckDB is itself heavy — bound the scope (smaller region / fewer indicators) when iterating. DuckDB is the persistence backend (the in-memory adapter was removed — `docs/adr/0001-eliminate-in-memory-storage-adapter.md`).
- **Per-indicator benchmarking** lives in `tests/perf/` — one parametrised pytest-benchmark test against `indicator_registry.all_specs()` produces one measurement per registered slug. Adding a new `@indicator` auto-registers a benchmark. Run with `make test-perf` (small scale) or `GHSCI_BENCH_SCALE={small,medium,large} make test-perf`. See `docs/architecture/BENCHMARKS.md`.
- **IndicatorWorker.\_validate\_params returns the typed model**, not a dumped dict. Every kernel with a `parameters_model` accesses params via attribute (`params.threshold_m`); the worker stamps a separate JSON-serialisable form on `parameters_json` / fingerprint inputs. (Dumping the model instead breaks every Family-1 access-score kernel — keep the typed return.)
