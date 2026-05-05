# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

GHSCI (Global Healthy and Sustainable City Indicators) is a 2025+ rebuild of the urban-indicator analysis tool used by the Global Observatory of Healthy and Sustainable Cities. **The legacy v0 codebase has been deleted.** The repo is currently in M0 of the v2 implementation roadmap — only test infrastructure, repository-port stubs, and the architecture documentation set are in place. There is no working API or frontend yet; M1 onward rebuilds them per the architecture contracts.

## Architecture (read first)

The full target architecture lives in [`docs/architecture/`](docs/architecture/) — 21 numbered docs read in order:

1. `01_TERMINOLOGY.md` — shared vocabulary
2. `02_DATABASE_ARCHITECTURE.md` — global orchestration DB + per-project spatial DB; **DuckDB ≥ 1.1 with spatial extension**
3. `03_STORAGE_ABSTRACTION.md` — repository ports + adapter pattern
4. `04_CONFIGURATION_MANAGEMENT.md` — `ProjectConfig` (Layer B) + `DeploymentConfig` (Layer A); `SourceSelection` + `DatasetMetadata` + `dataset_preset` model
5. `05_DATA_PIPELINE.md` — Raw / Standardized / Curated / Serving zones; loader contract; tooling (rasterio, pyogrio, exactextract, GeoParquet 1.1, COG via rio-cogeo, PMTiles, gtfs-kit)
6. `06_CANONICAL_DATA_MODEL.md` — minimum v1 tables; performance budgets
7. `07_INDICATOR_ARCHITECTURE.md` — hub doc for the indicator subsystem
8. `08_INDICATOR_AUTHORING.md` — Pydantic IDL contract for `@indicator`
9. `09_INDICATOR_LIFECYCLE.md` — catalog sync + validation surfaces
10. `10_INDICATOR_EXECUTION.md` — planner / worker / kernel
11. `11_INDICATOR_CATALOG.md` — 23-indicator v1 roster (5 families)
12. `12_ORCHESTRATION.md` — runs + tasks + DAG; SSE; cross-DB transaction policy
13. `13_REPORTS.md` — `@report` decorator + multilingual rendering
14. `14_SCENARIO_ARCHITECTURE.md` — scenarios active in v1; overlay model
15. `15_TESTING.md` — six-tier test pyramid; mandatory floor = Tiers 1+2+3
16. `16_SECURITY_AND_DEPLOYMENT.md` — single-tenant single-machine v1; backup/restore + corruption-recovery + structured-log schema playbooks
17. `17_API_DESIGN.md` — RFC 9457 errors, idempotency, SSE, `/catalog/enums`
18. `18_FRONTEND_ARCHITECTURE.md` — SvelteKit + Svelte 5 runes; PMTiles + MapLibre
19. `19_POPULATION_VERTICAL_SLICE.md` — first end-to-end workflow; 23 verifiable claims
20. `20_MIGRATION_STRATEGY.md` — phased rollout

The detailed implementation roadmap with runnable per-milestone acceptance checks lives in `~/.claude/plans/foamy-bubbling-whisper.md` (14 milestones, M0–M13).

## Implementation posture (binding)

1. **Greenfield structure, ported algorithms.** Modules and contracts are written fresh. Algorithm content (OSM tag rules, accessibility math, indicator formulas) is ported from legacy git history at milestone-time, not before.
2. **No parallel-run / no backward compatibility.** The legacy v0 code has been fully deleted. There is no fallback path. If something is reachable in `git log`, it can be referenced; nothing legacy ships in `main`.
3. **Tests with the code, not after.** Tier 1+2+3 are mandatory in the same PR as features (per `15_TESTING.md`). Tier 4+5 gate releases, not individual PRs.
4. **Per-milestone legacy audit.** Every milestone begins with a deliberate "what does the legacy reference repo (https://github.com/global-healthy-liveable-cities/global-indicators) carry that this milestone must capture?" pass. The audit is a deliverable.

## Common commands

### Backend (Python 3.12+; DuckDB ≥ 1.1)

```bash
# Install in editable mode (test extras include ruff + mypy + pytest-asyncio)
make install-dev   # = pip install -e .[test]

# Tests — see docs/architecture/15_TESTING.md
make test-fast        # Tier 1+2+3 against MemoryBackend (~60 s; every-commit cadence)
make test-pre-merge   # + Tier 4 (~15 min; pre-merge cadence)
make test-all         # + Tier 5 (~30 min; nightly / release cadence)
make test-perf        # performance / benchmark tests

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
```

There is currently **no `run-api.sh`** — the FastAPI surface ships in M1+. The repo is a Python library + test harness until then.

### Frontend (SvelteKit, in `svelte/`)

The frontend src/ has been reduced to a placeholder (M11 ships the buildout). The toolchain stays alive:

```bash
cd svelte
npm install
npm run dev          # serves the M0 placeholder page
npm run check        # svelte-check
npm run lint         # prettier --check + eslint
npm run build
```

### Style / typing

`pyproject.toml` configures `ruff` (lint + format; line-length 88, py312) and `mypy --strict`. Black + isort have been removed (ruff supersedes both). Pre-commit runs ruff via `.pre-commit-config.yaml`.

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

### Source layout (`src/ghsci/`) — current M0 state

```
src/ghsci/
├── __init__.py             # package root; documents the v2 module layout
├── storage/                # M0 stubs; M2 shapes; M4 DuckDB adapter
│   ├── __init__.py
│   └── memory/             # MemoryBackend stub (14 repository ports)
└── testing/                # public test surface
    ├── factories.py        # Pydantic factories (NotImplementedError until M3+)
    └── assertions.py       # invariant assertion helpers
```

Future milestones add: `settings/` (M1), `loaders/` (M5+), `indicators/` (M5+), `orchestration/` (M6), `api/` (M1+), `reports/` (M12).

## Notes / gotchas

- **The repo is intentionally non-functional as a service.** No FastAPI server runs. No CLI. M0 is test infrastructure only. M1 ships the first working slice.
- **Tests live in `tests/{decorator,unit,contract,integration,e2e,fixtures}/`.** A minimal top-level `tests/conftest.py` documents the per-tier fixture pattern.
- **`tests/contract/` parameterizes every test over `[duckdb, memory]`.** DuckDB tests skip with a clear `pytest.skip("DuckDB adapter lands in M4")` until M4 lands the adapter.
- **Lint rule `TID251`** rejects `import duckdb` outside `src/ghsci/storage/duckdb/` (per `03_STORAGE_ABSTRACTION.md`). The duckdb adapter directory will be created in M4.
- **Multi-statement DuckDB writes use `transactions.atomic()`.** Every adapter method that mutates state across more than one SQL statement (retire-then-insert; base + closure; catalog deletes + bulk inserts; indicator results + per-feature rows) must wrap the whole sequence in `with atomic(self._con):`. Ad-hoc inline `BEGIN`/`COMMIT` is not allowed — `src/ghsci/storage/duckdb/transactions.py` is the single audit point. The helper *must not nest* on the same connection (defensive ROLLBACK on enter would terminate the outer transaction). Memory backend mutates dicts (statement-atomic in CPython) and has no equivalent — see `src/ghsci/storage/memory/__init__.py` for the rationale.
- **FK integrity for `indicator_result.feature_id` is application-layer.** The SQL FK was dropped in migration 0006 because DuckDB v1.x blocks UPDATEs on FK-referenced parents. `IndicatorResultRepository.write_indicator_results` validates every `feature_id` against `curated.feature` inside the same `atomic()` block; both backends raise `NotFoundError` on missing. Future adapters that drop FKs for the same DuckDB-limitation reason must replicate this pattern (advisory FK + same-transaction app-layer validation).
- **Same dropped-FK pattern applies to `feature_relationship.{parent,child}_feature_id` and `feature_relationship_closure.{ancestor,descendant}_feature_id`** (migration 0003, dropped in M5 slice 4). The retire-then-insert RMW on `curated.feature` would otherwise be unworkable once any relationship references a feature row. Integrity is enforced by `FeatureRelationshipRepository.bulk_upsert_current_relationships` accepting only valid feature ids — the loader (or any caller) is responsible for sourcing them from a prior `bulk_insert_features` result or from upstream loader results passed via `LoaderRunResult.applied`.
- **Migrations directory is empty.** M3 lands `migrations/v1/global/0001_orchestration.sql` + `migrations/v1/project/0001_*.sql` through `0008_reports.sql`.
- **Many pyproject.toml dependencies will be pruned in M1+** as each milestone validates which deps it actually uses. Untouched in M0 to avoid premature removal of something a later milestone needs.

## Current code state by metric

- Python source under `src/ghsci/`: **~415 LOC** (was ~46,500 in legacy)
- Test files: 3 canary tests + 1 minimal conftest
- Architecture docs: 21 files, ~7,600 lines, internally consistent
- Roadmap: 14 milestones with runnable acceptance checks in `~/.claude/plans/foamy-bubbling-whisper.md`
