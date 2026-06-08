# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

GHSCI (Global Healthy and Sustainable City Indicators) is a 2025+ rebuild of the urban-indicator analysis tool used by the Global Observatory of Healthy and Sustainable Cities. **The legacy v0 codebase has been deleted.** The repo is a working v2 implementation at roughly the **M9–M10 milestone** (numbering per the original roadmap): a full FastAPI service, durable orchestrator with SSE event streams, lineage emission, scenario compare endpoints, and a complete indicator catalog. Population, network, and grid pipelines run end-to-end through the resolver.

**Legacy reference (binding).** The authoritative "legacy code" is [`healthysustainablecities/global-indicators`](https://github.com/healthysustainablecities/global-indicators), checked out locally at **`/Users/rschifan/Desktop/projects/global-indicators`** (kept on `main`). **Always use this checkout as the canonical legacy reference** for algorithm porting, per-milestone legacy audits, and parity validation — it is what `tests/parity/` and `scripts/run_las_palmas_apply.py` resolve against for legacy code + bundled `process/data` inputs. The v0 *engine* is deleted from this repo's working tree, but the legacy behaviour source-of-truth lives in that external checkout. (One exception: the Las Palmas parity **reference outputs** — the "answer key" CSVs at `…/projects/ghsci-example/example_ES_Las_Palmas_2023/` — are a generated artifact that lives only there, so the parity suite still reads that one path for outputs. Do NOT use the duplicate legacy-code copy at `…/ghsci-example/global-indicators`.)

## Architecture (read first)

The full target architecture lives in [`docs/architecture/`](docs/architecture/) — 20 numbered docs read in order, plus working references:

1. `01_TERMINOLOGY.md` — shared vocabulary
2. `02_DATABASE_ARCHITECTURE.md` — global orchestration DB + per-project spatial DB; **DuckDB ≥ 1.1 with spatial extension**
3. `03_STORAGE_ABSTRACTION.md` — repository ports + adapter pattern
4. `04_CONFIGURATION_MANAGEMENT.md` — `ProjectConfig` (Layer B) + `DeploymentConfig` (Layer A); `SourceSelection` + `DatasetMetadata` + `dataset_preset` model
5. `05_DATA_PIPELINE.md` — Raw / Standardized / Curated / Serving zones; loader contract; tooling
6. `06_CANONICAL_DATA_MODEL.md` — minimum v1 tables; performance budgets
7. `07_INDICATOR_ARCHITECTURE.md` — hub doc for the indicator subsystem
8. `08_INDICATOR_AUTHORING.md` — Pydantic IDL contract for `@indicator`
9. `09_INDICATOR_LIFECYCLE.md` — catalog sync + validation surfaces
10. `10_INDICATOR_EXECUTION.md` — planner / worker / kernel
11. `11_INDICATOR_CATALOG.md` — indicator roster (5 families, 45 registered slugs)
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
- `M5_ACCEPTANCE.md`, `M6_ACCEPTANCE.md`, `M7_PLAN.md`, `M8_PLAN.md`, `M10_*` — milestone acceptance / plan archives (historical)

The detailed implementation roadmap lives in `~/.claude/plans/foamy-bubbling-whisper.md`.

## Implementation posture (binding)

1. **Greenfield structure, ported algorithms.** Modules and contracts are written fresh. Algorithm content (OSM tag rules, accessibility math, indicator formulas) is ported from legacy git history at milestone-time and validated against the legacy reference checkout.
2. **No parallel-run / no backward compatibility.** The legacy v0 code has been fully deleted; nothing legacy ships in `main`. When duplication is needed (e.g., legacy vs modern indicator formulas), the architecture's "different formula → different slug" rule applies (see `__legacy` slugs).
3. **Tests with the code, not after.** Tier 1+2+3 are mandatory in the same PR as features (per `15_TESTING.md`). Tier 4+5 gate releases.
4. **Codex adversarial-review loop.** Substantial changes go through `/codex:adversarial-review`; findings are addressed before merge with regression tests (recent example: GhsPopLoader removal and RasterGridLoader hardening, M10.6.4 task series #120–#127).
5. **Loader specifications stay in sync with code.** Every builtin loader has a normative specification at `docs/architecture/specs/loaders/<integration_role>.md` (template + discipline in `docs/architecture/specs/README.md`). Changing a loader's role, upstreams, parameters, produced types, or expectations requires updating its spec **in the same PR**; `tests/unit/test_loader_spec_parity.py` enforces it (CI fails on drift). Adding a loader requires a new spec file copied from `docs/architecture/specs/SPEC_TEMPLATE.md`.

## Common commands

### Backend (Python 3.12+; DuckDB ≥ 1.1)

```bash
make install-dev      # = pip install -e .[test]

# Tests
make test-fast        # Tier 1+2+3 against MemoryBackend (every-commit)
make test-pre-merge   # + Tier 4 (pre-merge)
make test-all         # + Tier 5 (nightly / release)
make test-parity      # Las Palmas legacy-v0 parity (slow; needs the global-indicators checkout)

# Per-tier:
make test-decorator   # Tier 1
make test-unit        # Tier 2
make test-contract    # Tier 3 (parameterized over [duckdb, memory])
make test-integration # Tier 4
make test-e2e         # Tier 5

# Single test:
pytest tests/unit/test_canary.py::test_pydantic_strict_mode_available -v

# Quality gates:
make lint             # ruff check + ruff format --check
make type-check       # mypy --strict

# Run the API locally (FastAPI is shipped):
uvicorn ghsci.api:create_app --factory --reload
```

### Frontend (SvelteKit, in `svelte/`)

```bash
cd svelte
npm install
npm run dev          # serves the M0 placeholder page
npm run check        # svelte-check
npm run lint         # prettier --check + eslint
npm run build
```

### Style / typing

`pyproject.toml` configures `ruff` (lint + format; line-length 88, py312) and `mypy --strict`. Pre-commit runs ruff via `.pre-commit-config.yaml`.

## Architecture (big picture)

### Fixed design constraints

- **DuckDB-first in v1**, with PostgreSQL/PostGIS as a forward constraint: application code depends on **repository interfaces** (per `03_STORAGE_ABSTRACTION.md`), never on DuckDB SQL directly.
- **DuckDB ≥ 1.1 with spatial extension mandatory** (per `02_DATABASE_ARCHITECTURE.md`). The `StorageManager` loads `INSTALL spatial; LOAD spatial;` on every connection.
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
├── catalog/                   # source/preset catalogs
├── indicators/                # @indicator decorator, registry, builtin kernels
│   └── builtins/              # 45 registered indicators (5 families; 19 __legacy slugs)
├── loaders/                   # @source_loader, runner, DAG resolver
│   ├── builtins/              # RegionLoader, GridLoader, RasterGridLoader, NetworkLoader, OsmLoader, GtfsLoader, AccessibilityLoader, OpenSpaceLoader, PoiLoader, SamplePointLoader
│   ├── data/                  # bundled reference data
│   └── taxonomies/
├── migrations/v1/             # 0001..0008 SQL migrations (global + per-project)
├── orchestration/             # Orchestrator, DAG builder, resolver, SSE bus
├── settings/                  # ProjectConfig, DeploymentConfig, SourceSelection
├── storage/                   # repository interfaces + memory + duckdb adapters
│   ├── duckdb/
│   ├── interfaces/
│   └── memory/
└── testing/                   # public test surface (factories, assertions)
```

## Key working pieces (verified, not aspirational)

### Loaders
- **RegionLoader**: bbox or file-based polygon (`kind="bounds"`/`"file"`); optional `urban_clip` for legacy-equivalent intersection
- **RasterGridLoader**: vectorise raster pixels into grid_cell features. Configurable `pixel_inclusion`, `min_intersection_pct`, `min_value_threshold`, `round_value`, `validate_as_cog`. The default population loader. **Mode A** = uploaded `source_path`; **Mode B** = `fetch` spec → auto-download the population raster for the AOI (WorldPop per-country 100 m, or GHSL GHS-POP 3-arcsec tiles) via `resolve_runtime_params` (`_population_fetch.py`). Presets: `ghs_pop_2023a` (upload), `worldpop_r2025a`, `ghsl_ghs_pop_r2023a`.
- **GridLoader**: synthetic tessellation (degree or metric mode) for non-raster grids
- **NetworkLoader**: pyrosm + osmnx pedestrian network; `apply_osmnx_simplify` knob
- **OsmLoader / OpenSpaceLoader / PoiLoader / GtfsLoader / AccessibilityLoader / SamplePointLoader**: domain-specific loaders for accessibility indicator chain

See `docs/architecture/LOADER_CONFIGURATION.md` for the single-page configuration reference, and `docs/architecture/specs/loaders/<integration_role>.md` for each loader's normative specification (kept in sync with code by `tests/unit/test_loader_spec_parity.py`).

### Indicators
45 registered slugs across 5 families. 19 `__legacy` variants reproduce the legacy v0 formulas exactly (verified: 19/19 indicator-formula parity tests pass against the Las Palmas reference checkout). Modern slugs use the geospatial-correct algorithms.

### Orchestration & API
- Resolver maps `ProjectConfig` → loader chain + sources + params per integration_role
- M10.7 closure: the resolver wires the full accessibility-family chain when `sources.osm` is configured — `[RegionLoader, RasterGridLoader, OsmLoader, NetworkLoader, SamplePointLoader, PoiLoader, OpenSpaceLoader, AccessibilityLoader]`, plus `GtfsLoader` when `sources.gtfs` is non-empty (inserted ahead of `AccessibilityLoader`). 44 of 45 indicators auto-schedule end-to-end; density emission is enabled unconditionally (target_year + grid_cells_crs + pop_attribute_key all set from project config).
- Orchestrator runs the DAG sequentially with cross-DB transaction policy
- SSE event stream for progress; cancellation; resume after orphaned runs
- API endpoints for project list/save, **draft save+get**, apply, runs, tasks, events, cancel, scenario compare, catalog enums
- **Config authoring is a draft → snapshot model.** The web UI autosaves a *partial, permissive* draft (`projects.draft_config_json`, written by `save_draft` / `PUT /projects/{id}/draft` — no full `ProjectConfig` validation); completeness is enforced only at apply, which freezes an immutable `project_config_snapshot`. The runes `projectStore` holds the current project, hydrates from `GET …/draft`, and resumes via a `localStorage` id pointer. See `04_CONFIGURATION_MANAGEMENT.md` "Draft vs snapshot".

## Notes / gotchas

- **Multi-statement DuckDB writes use `transactions.atomic()`.** Every adapter method that mutates state across more than one SQL statement (retire-then-insert; base + closure; catalog deletes + bulk inserts; indicator results + per-feature rows) wraps the whole sequence in `with atomic(self._con):`. Ad-hoc inline `BEGIN`/`COMMIT` is not allowed — `src/ghsci/storage/duckdb/transactions.py` is the single audit point. The helper *must not nest* on the same connection. Memory backend mutates dicts (statement-atomic in CPython) and has no equivalent — see `src/ghsci/storage/memory/__init__.py`.
- **FK integrity for `indicator_result.feature_id` is application-layer.** The SQL FK was dropped in migration 0006 because DuckDB v1.x blocks UPDATEs on FK-referenced parents. `IndicatorResultRepository.write_indicator_results` validates every `feature_id` against `curated.feature` inside the same `atomic()` block; both backends raise `NotFoundError` on missing. Future adapters that drop FKs for the same DuckDB-limitation reason must replicate this pattern.
- **Same dropped-FK pattern applies to `feature_relationship.{parent,child}_feature_id` and `feature_relationship_closure.{ancestor,descendant}_feature_id`** (migration 0003, dropped in M5 slice 4). Integrity is enforced by `FeatureRelationshipRepository.bulk_upsert_current_relationships` accepting only valid feature ids.
- **Lint rule `TID251`** rejects `import duckdb` outside `src/ghsci/storage/duckdb/` (per `03_STORAGE_ABSTRACTION.md`).
- **General-purpose loaders need per-instance produced_observation_keys.** Static `LoaderSpec.produces_observation_keys` is not enough for loaders like `RasterGridLoader` whose attribute_key is configurable. The resolver's `_resolve_schedulable_indicator_slugs` accepts `params_by_role` and merges per-instance `attribute_key` into the planner's produced-keys set. Skip this and the planner returns `indicator_slugs=[]` despite the loader writing valid observations (silent feature loss).
- **Pixel ids in `RasterGridLoader` are raster-global, not window-local.** `record_ref = "px_{row_off+r}_{col_off+c}"`. Without the offset, the same physical pixel gets a new UUID5 every time the region polygon shifts, breaking deterministic-replay semantics that scenarios depend on.
- **Loaders that read external files implement `source_fingerprint`.** Without it, the runner falls back to params/upstream-id identity for the idempotency key — a re-apply after the source bytes change at the same path could reuse a stale ingestion_run id and silently mutate canonical rows under wrong lineage.
- **Population auto-fetch (`RasterGridLoader` Mode B) downloads into a local clip, then reuses the upload path.** `resolve_runtime_params` runs before `source_fingerprint`: it derives the AOI from the (unbuffered) region, downloads via `_population_fetch.fetch_population_raster`, and injects `source_path` — so the *existing* byte-hash fingerprint (over the local clip) works unchanged; **no Mode-B fingerprint needed**. Two non-obvious provider traps (both verified live, both content-addressed in `cache.dir/population`): (1) **WorldPop's server ignores HTTP Range requests** (a `Range` GET returns the full file), so `/vsicurl` windowed reads are impossible — the whole per-country file (~90 MB) is downloaded once and windowed locally; R2025A 100 m has constrained only, so unconstrained falls back to the 2000-2020 product. (2) **GHSL GHS-POP 3-arcsec WGS84 is a sparse global grid of 10°×10° ZIP tiles** (`…_R{row}_C{col}.zip`, NW anchor lon `-180.01` / lat `89.1`); ocean tiles 404 (skip them), land tiles are mosaicked + clipped. The resolver injects `fetch_cache_dir` (new `resolve_apply_args` kwarg, threaded from the route) + `fetch_country_alpha2` + `year` (from `target_year`); every injected key MUST be a declared `RasterGridLoaderParams` field because `derive` re-validates `ctx.params` under `extra="forbid"`. The apply path builds `pop_params` from `resolve_source_selection(...)` so a preset's `default_params.fetch` is merged (it read raw config before, so a preset-only source arrived empty).
- **Optional upstreams use `LoaderSpec.optional_upstream_loaders`.** They are honored only when the caller (the resolver) includes the producing loader in the apply's loader set — `topological_order` NEVER auto-pulls them from the global registry (every builtin is always registered, so registry-presence is the wrong gate). A GTFS-less project leaves `GtfsLoader` out of the chain, and `build_apply_dag` must not re-add it from the registry: doing so scheduled a `gtfs` task the runner failed for lack of a registered data_source, and the fail-fast then skipped RasterGrid + every other ready task (only `region` produced). Fixed in `topological_order` (optional upstreams = edges only when in the input set) **and** in the orchestrator's now dependency-aware loader-failure handling (an independent loader failure only skips its transitive dependents, not unrelated ready siblings). The runner exposes optional upstreams in the `upstreams` dict only when produced; consuming `derive()` must handle `upstreams.get(role) is None`. M10.7.2 introduced this for AccessibilityLoader's `gtfs` upstream (a project without GTFS still produces walkable destinations).
- **`sample_point` features are stored in the network's metric CRS, not EPSG:4326.** Every other `curated.feature` layer (region, grid_cell, poi, open_space) is canonical EPSG:4326, but `SamplePointLoader` emits points in the network's `target_crs` (they're generated by walking the projected network and consumed by `AccessibilityLoader` in that same metric space — see `sample_point.py` "Sample points inherit that CRS"). So map read paths (`read_layer_tile`, `list_current_features_geojson` in `storage/duckdb/feature.py`) must resolve the per-layer storage CRS via `_layer_geometry_crs` (which reads the network sentinel's `target_crs` for `sample_point`) and transform FROM it. Hardcoding `ST_Transform(..., 'EPSG:4326', ...)` for `sample_point` makes the UTM-metres-vs-4326-tile-envelope intersect match nothing → every sample_point tile silently 204s (features exist but never render). Any NEW reader of `sample_point` geometry must transform from this CRS, not assume 4326.
- **AccessibilityLoader reads its population observation key from `pop_attribute_key`.** When unset, falls back to the v2 year-suffixed `f"population_total_{target_year}"`. The resolver passes `raster_grid_params["attribute_key"]` (the value RasterGridLoader was actually configured with — usually `"population_total"` from the population contract, but operator overrides flow through) so density emission stays consistent with whatever RasterGridLoader actually wrote. Without this dynamic override, a custom population attribute_key silently emits zero density observations and breaks Family 2/3 composites end-to-end.
- **Las Palmas full-chain runs are slow under MemoryBackend.** Loader chain alone is ~15 min on a Las-Palmas-sized region (4540 cells × 6 destination categories × multi-source Dijkstra); per-indicator compute against MemoryBackend's O(N) scans makes the 45-indicator sweep impractical for iteration. Use `scripts/run_las_palmas_apply.py` with `GHSCI_RUN_INDICATORS={off,sanity,all}` and `GHSCI_BACKEND={duckdb,memory}` (duckdb is the default and ~6x faster).
- **Per-indicator benchmarking** lives in `tests/perf/` — one parametrised pytest-benchmark test against `indicator_registry.all_specs()` produces 45 measurements per run. Adding a new `@indicator` auto-registers a benchmark. Run with `make test-perf` (small scale) or `GHSCI_BENCH_SCALE={small,medium,large} make test-perf`. See `docs/architecture/BENCHMARKS.md`.
- **IndicatorWorker.\_validate\_params returns the typed model**, not a dumped dict. Every kernel with a `parameters_model` accesses params via attribute (`params.threshold_m`); the worker stamps a separate JSON-serialisable form on `parameters_json` / fingerprint inputs. Prior versions dumped the model and broke every Family-1 access-score kernel — the benchmark suite is what surfaced this in 2026-05.

## Current code state by metric

- Python source under `src/ghsci/`: **~29,000 LOC**
- Test files: ~80 across unit / contract / integration / parity / e2e / decorator
- Tests passing: **1,053** (Tier 1+2+3, post-M10.7.5) + 7 skipped
- Architecture docs: 20 numbered + working references
- Indicator catalog: 45 slugs (19 `__legacy` + 26 modern). 44/45 auto-schedule when `sources.osm` is configured.
- Loader builtins: 10. **OSM is a mandatory source** (`ProjectSources.osm` is required — there is no population-only mode), so every apply resolves the full chain `[Region, RasterGrid, Osm, Network, SamplePoint, Poi, OpenSpace, Accessibility]`, plus `GtfsLoader` when transit is configured (9 loaders).
