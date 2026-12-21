# Testing Strategy

This document defines the testing architecture for GHSCI. It is the testing counterpart to the contracts in [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md), [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md), [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md), and [`03_STORAGE_ABSTRACTION.md`](03_STORAGE_ABSTRACTION.md). It commits the project to a layered test posture so contributors and reviewers know where each kind of bug should be caught.

Industry-standard pattern (dbt, Dagster, Airflow, OMOP analytical platforms): data platforms have **distinct test layers** with distinct fixture conventions, because data-platform bugs come in shapes unfamiliar to ordinary application code (data drift, lineage breakage, idempotency violations).

## Test layers

```mermaid
flowchart TD
    a["Tier 1: Decorator tests<br/>(metadata + sync validation)"] --> b["Tier 2: Kernel unit tests<br/>(no DB, fabricated typed inputs)"]
    b --> c["Tier 3: Repository contract tests<br/>(ephemeral DuckDB)"]
    c --> d["Tier 4: Loader integration tests<br/>(against real Standardized assets)"]
    d --> e["Tier 5: Apply smoke tests<br/>(end-to-end vertical slice)"]
    e --> f["Tier 6: Data-quality / expectation tests<br/>(continuous, post-apply)"]
```

Each tier has a clear cost/benefit and a clear bug class it catches. Higher tiers do not substitute for lower ones.

### Tier 1: Decorator tests

**Catches:** invalid `@indicator` / `@source_loader` declarations (unknown `value_type`, slug collision, missing required fields, parameter JSON Schema invalid, dependency cycles).

**Shape:**

- Per indicator / per loader: import the module; assert it registers without raising `IndicatorDefinitionError` / `LoaderDefinitionError`.
- Across the whole registry: run catalog sync against an in-memory test catalog; assert it succeeds, the manifest hash is stable, and the dependency graph is acyclic.

**Cost:** trivial. Run on every commit.

### Tier 2: Kernel unit tests

**Catches:** logic bugs in indicator kernels and loader `derive` / `standardize` / `to_curated` steps.

**Shape:**

- Hand the kernel a fabricated typed `Inputs` object built from Pydantic factories; assert the returned `IndicatorResultRow` / `CuratedWriteBatch` matches expectations.
- **No database access.** No repository ports. No file I/O outside the `ctx.work_dir` scratch path.
- Use `pytest` parametrize for edge cases: empty inputs, single-row inputs, malformed-but-valid inputs, max-size inputs.

**Conventions:**

- Kernel/loader tests live under `tests/unit/` (e.g. `tests/unit/test_indicator_kernels.py`, `tests/unit/test_indicator_decorators_*.py`, `tests/unit/test_<role>_loader.py`), with the decorator tier in `tests/decorator/`.
- A small shared `IndicatorTestKit` / `LoaderTestKit` provides: - Builders: `make_features(feature_type, n=...)`, `make_observations(attribute_key, n=...)`, `make_indicator_result_set(...)`. - Assertions: `assert_result_rows(rows, expected, tolerance=...)`, `assert_fingerprint_deterministic(kernel_fn, inputs, params)`, `assert_value_type_conformance(rows, declared_value_type)`.
- Tests must run **without a DuckDB file**, **without network**, and **in under 100ms each**.

**Cost:** small. Run on every commit. The dominant unit-test layer.

Native geospatial unit tests may exercise a compact real-data fixture when a fabricated
array cannot expose CRS, mask-band, scale/offset, or coverage-fraction behaviour. Those
fixtures must cover the smallest heterogeneous window that makes the scientific oracle
bite; production-scale throughput belongs in `tests/perf/`, not in every correctness
case.

### Tier 3: Repository contract tests

**Catches:** divergence between storage backends (DuckDB now, PostgreSQL later) — bugs where the same operation produces different behavior in different backends.

**Shape:**

- For each repository port (`FeatureRepository`, `ObservationRepository`, `IndicatorResultRepository`, etc.) define a single contract test suite.
- The suite exercises every method's contract: round-trip writes/reads, current-row uniqueness invariants, idempotency guards, cycle rejection, scenario-aware reads (active in v1), error contracts.
- Suite runs **once per registered backend**: against DuckDB in v1; against PostgreSQL when added in v2. v1 ships a single adapter, so today the suite runs against a real, ephemeral temp-file DuckDB (the in-memory fake was removed — see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)).

**Conventions:**

- One `tests/contract/test_<port>_contract.py` file per port.
- Each test builds its backend through the shared ephemeral-DuckDB helper (`tests/_support/duckdb_backend.py`): a function-scoped, temp-file `DuckdbBackend`, closed on exit. When PostgreSQL is added the suite parameterizes over both.
- Tests are SQL-agnostic — they use only repository methods.

**Cost:** medium. Run in CI. Catches the highest-impact bugs (silent backend divergence) at the earliest possible point.

CI runs Tier 3 concurrently with Tiers 1–2. Test tiers describe bug classes and fixture
contracts, not a requirement to serialize independent jobs. Every gate must succeed
before merge.

### Tier 4: Loader integration tests

**Catches:** bugs in loader fetch / standardize / derive logic that require real assets (real OSM PBFs, real GHS-POP rasters, real GTFS feeds) to surface.

**Shape:**

- Per loader: a small fixed set of "golden" Raw inputs (committed to the repo as test fixtures, or fetched once and content-pinned).
- Loader runs end-to-end through standardize + to_curated; asserts - The Standardized contract is satisfied (Pydantic validation). - The expectation suite passes. - Curated row counts and key statistics match a recorded baseline.
- Quarantine assertions where applicable (deliberately bad rows in the fixture should land in `ingestion_quarantine`, not be silently dropped).
- **GTFS-specific:** the GTFS loader integration test exercises `gtfs-kit`'s built-in validation (structural + type + referential integrity) plus the loader's domain-specific Pydantic `GtfsExpectations` (calendar coverage, headway plausibility, mode-filter coverage, stops within region). **No JVM-based validator** — the MobilityData reference validator is Java and contradicts the Python-only deployment posture (CI's one JVM is veraPDF for the report PDFs, below, because no Python PDF/UA validator exists); we accept that we don't get full GTFS-publisher spec conformance certification (which we don't need as a consumer of GTFS).

**Conventions:**

- `tests/integration/loaders/test_<provider>_<role>_e2e.py`.
- Fixtures under `tests/integration/loaders/fixtures/` — content-addressed; small subsets of real data (≤ 10 MB each).
- Marked `@pytest.mark.integration`; runs on every push and PR that reaches the backend (`ci.yml`, the contract job) and again nightly on main at rest (`nightly.yml`).

**Cost:** higher. Run locally (`make test-integration`) before pushing a loader change.

### Tier 5: Apply smoke tests

**Catches:** orchestration / DAG bugs, end-to-end pipeline bugs, serving-view contract bugs.

**Shape:**

- One smoke test per shipped vertical slice. v1: the population vertical slice (`19_POPULATION_VERTICAL_SLICE.md`).
- Test triggers a full project apply via the orchestrator API; assert run reaches `succeeded` (or `partial_success` with named expected failures); assert canonical rows exist with expected counts; assert serving views are populated; assert OpenLineage events are emitted at run + per-task levels.

**Conventions:**

- `tests/e2e/test_<slice>_apply.py`.
- Marked `@pytest.mark.e2e`; runs with Tier 4, and again nightly.
- Uses real DuckDB project DB in a `tmpdir`; no external network (test fixtures are pre-fetched).

**Cost:** highest. Tier 4 and 5 together take about four minutes in CI without the `pipeline` tests and eight with them, inside the contract job.

### Tier 6: Data-quality / expectation tests

**Catches:** data drift, source format changes, upstream-data quality regressions — bugs that aren't in our code but still break our results.

**Shape:**

- The same `ExpectationSet` Pydantic models declared on each loader.
- Run **every project apply** as a gate — failure rates above per-loader threshold abort the apply (already specified in the validation gate in `05_DATA_PIPELINE.md`).
- For continuous monitoring (deferred to v2): a periodic suite that re-runs expectation checks against currently-loaded canonical state and reports drift over time.

**Cost:** runs in production / on every apply, not in CI. Monitoring overlay is v2.

## Conventions across all tiers

### Determinism

Every test must be deterministic given fixed inputs. Sources of non-determinism that must be controlled:

- Wall-clock time → use a fake clock fixture.
- Random sampling → seeded; the seed is part of the test parameters.
- Tie-breaking in sort order → tests must specify ordering explicitly.
- Concurrent task ordering → tests await all tasks and assert against the final state, not interleavings.

### CI scheduling and timing

- Parallel pytest suites use xdist work stealing. Native geospatial cases have a much
  longer tail than pure tests, so the default static batching can leave hosted-runner
  cores idle without increasing coverage.
- Independent mandatory gates (lint, type-check and Tiers 1–2 in one job; Tiers 3–5 in
  another) start concurrently, and `promote` waits for all of them. GitHub required checks
  would own the merge barrier; the repository's plan does not offer them yet
  (`docs/DEPLOY.md`).
- Functional suites disable the pytest-benchmark plugin. Benchmarks run serially and only
  through `make test-perf`.
- Live-provider tests carry the `network` marker and are excluded from deterministic
  Tier 4. `make test-network` runs the three that check a provider answers (Geofabrik,
  the population rasters, the report basemap) serially in a weekly workflow; the ones
  that validate the heat and green methods are run by hand. So an
  upstream timeout reports provider health without masquerading as a code regression or
  delaying every pull request.
- CI writes JUnit timing data and reports the slowest tests. The every-commit critical-path
  target is under 10 minutes. The hang guard is per test: `PYTEST_TIMEOUT` (five minutes,
  thread method) fails a hung test by name in every gate tier, and the job timeout is only
  the backstop.
- Every Python CI job sets `GHSCI_REQUIRE_POSTGRES=1`: if the Postgres legs cannot run (no
  DSN, server edition not importable, server not answering), the run stops before its
  first test instead of skipping them under a green check.
- Under GitHub Actions a failed test is also written as an error annotation
  (`tests/_support/github_annotations.py`): the run's checks name the first eight with the
  tail of their report, and list every failure, so a red gate can be read without opening
  the job log.

### Report standards (`make test-reports`)

The report PDFs claim PDF/UA-1 (accessible) and PDF/A-2a (archival). Typst
refuses to write a file that breaks a rule it can check (an image without alt
text, a glyph no font has), and Tier 2 checks the rest it can see: pages, text,
tags, `/Lang`, byte determinism, no cut-off line. `tests/reports` renders the
spatial report in every shipped language whose fonts ship and runs veraPDF, the
reference validator, on each file for both standards; it fails, never skips,
without veraPDF. CI's `python` job runs it on every push, with the box's Java
and a hash-pinned veraPDF, and `promote` waits for it.

### Fingerprint-determinism check

Every kernel test asserts that running the kernel twice with the same inputs produces the same `IndicatorResultRow` set, **and** that the indicator's input fingerprint is identical for both runs. This catches hidden non-determinism early (it's also the property the production duplicate-run guard relies on).

### No mocks of canonical state

Tests that need canonical state use a real, ephemeral DuckDB (not a hand-rolled fake — see [`../adr/0001-eliminate-in-memory-storage-adapter.md`](../adr/0001-eliminate-in-memory-storage-adapter.md)), but **kernels never receive mocked repositories** — kernels never receive repositories at all. The `Inputs` object is fabricated directly.

This means we don't need mock libraries for kernel tests. Tests stay fast and easy to read.

### Imports and threads

**A process finishes its imports before it starts threads.**
- **Why.** Python takes one lock per module while importing it. Two threads whose first imports take two locks in opposite orders deadlock, and CPython raises `_DeadlockError` in one of them.
- **How it happened here.** A package whose `__init__` imports its own submodules inverts the order as soon as one thread imports the package and another a submodule. That stopped a data preparation run with `deadlock detected by _ModuleLock('ghsci.cache.sources')`.

The rules, each held by `tests/unit/test_imports_and_threads.py`:

- **First-party code loads at startup.**
  - A package the pool threads import is imported at module top somewhere on the startup path, so `python -m ghsci.orchestration.worker` and the API load it on the main thread.
  - A function-local first-party import needs a comment naming the cycle it breaks.
- **Lower layers never import upper ones.** The import contracts in `pyproject.toml` hold it:
  - `ghsci.cache` never imports the loaders, indicators, orchestration, workflow or API;
  - `ghsci.loaders` never imports `ghsci.indicators`.
  - A shared primitive goes below both, like `ghsci._abort` and `ghsci._hashing`.
- **Third-party imports deferred inside functions go in the preload.** A module imported inside a function in `loaders/`, `indicators/`, `spatial/` or `roi/` is listed in `ghsci/orchestration/preload.py`. The orchestrator imports that list before it starts the download, publication and indicator pools. The test compares the list with the source both ways, so a missing entry and a stale one both fail.
- **What no scan sees is logged.** The worker reports any top-level package first imported on a thread other than the main one: `module first imported on thread …`. A library's own deferred imports are the usual case, along with a module found by name. Add each one to `FOUND_RUNNING` in `preload.py`, with what triggers it. The Las Palmas parity runs log none.

### Fixture conventions

- Builders for typed project configs (`make_project_config`, `make_project_sources`, `make_osm_source`, `make_population_source`) live in `src/ghsci/testing/factories.py` and are part of the public test surface for downstream contributors.
- Real-data fixtures (small OSM extracts, small rasters, small GTFS feeds) live under `tests/<tier>/fixtures/` and are content-addressed (filename includes `sha256` prefix; consistent with the Raw zone convention from `05_DATA_PIPELINE.md`).

## What this commits the project to

The architecture tier model defines six discrete bug classes; the **mandatory floor** is tighter than the full pyramid to remain sustainable for an academic team.

**Mandatory (block PR merge):**

- **Tier 1 (decorator)** — every shipped `@indicator`, `@source_loader`, `@report` lands with its decorator/sync test. Trivial to write; catches the largest class of registration bugs at zero CI cost.
- **Tier 2 (kernel-only unit)** — every shipped kernel lands with at least one happy-path + one edge-case test against fabricated typed `Inputs`. ≤ 100 ms each; runs on every commit.
- **Tier 3 (repository contract)** — every new repository-port method lands with a contract test that runs against the ephemeral DuckDB backend. It passes before merge.
- **Tier 4 (loader integration)** — runs on every push and PR that reaches the backend, against content-pinned fixtures, and `promote` waits for it. A loader that fetches external data lands with one.
- **Tier 5 (apply smoke / E2E)** — runs with Tier 4. Catches DAG and orchestration regressions before they deploy, not the morning after.

**Recommended (run, but do not block individual PR merge):**

- **Tier 6 (data quality / `ExpectationSet`)** — runs at every project apply at runtime via the validation gate (already enforced by [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md)). Continuous-monitoring overlay is v2.

**Hard gates beyond the floor:**

- **Tier 3 must pass on both DuckDB and PostgreSQL before any second-backend release.**
- **Tier 5 (the marquee population apply test) must pass on every release-candidate** — the contract that the architecture's claims actually hold end-to-end.

**Where each runs.** Every push and PR: `ci.yml` — `make lint type-check` and Tiers 1–2 in one job, always; Tiers 3–5, DuckDB and PostgreSQL, in another (Tier 4 + 5 on a Postgres cluster of the job's own) with the deploy-config checks, when the change reaches the backend; the frontend checks when it reaches the web app. `scripts/ci_changes.py` decides from the files that differ — from the base on a PR, from `production` on main — and skips a job only when it can name why (a web-app-only change cannot reach Tier 3–5; a backend-only one cannot reach the frontend). It is the only gate before production: deploy ships nothing CI did not pass, and runs no tests of its own (ADR 0010). PRs that touch the indicator execution path add the city-scale indicator certification on the embedded edition (`indicator-cert.yml`); both editions and the write-path scaling contracts are certified nightly on main, and by hand on any branch. Nightly: Tiers 4 and 5 again, on main at rest. Indicator timing is measured deliberately (`docs/architecture/BENCHMARKS.md`).

Tiers 4 and 5 were nightly-only while they were thought too slow for every push. They run inside the contract job, in one session (`make test-integration-e2e`), because one Tier 5 test takes over eight minutes and the other workers would wait for it. So a change that breaks them no longer deploys first and goes red the morning after. The exception is a test marked `slow`, which only nightly runs (`make test-integration-e2e SKIP_SLOW=1` in `ci.yml`). There are two: the runs that make missing grid layers again, on the embedded edition (a pull request runs them on PostgreSQL), and the reference project's routing-layout parity under `legacy_v4_16`: it runs the whole project twice per methodology, minutes and about 2 GB apiece, and several at once beside every other job's tests crashed CI workers on the shared host. Under the default methodology, `legacy_v0`, it is a `pipeline` test instead: CI runs it whenever the change reaches the computation (the package below its delivery layer, the server edition, the shared test support, the locks), with the real-feed GTFS and network-construction tests marked the same way, and leaves all of them out of a change that cannot move a computed value (the API, auth, reports, the web app). Nightly runs every one. Tier 6 runs at apply time, by construction.

## What is not addressed

- **Property-based testing** (Hypothesis, etc.). Useful for kernel tests but not architecturally mandated. v2 may add property-test conventions for indicators with known mathematical invariants (monotonicity, scale invariance, etc.).
- **Performance regression testing.** v1 has the `test-performance` make target but no SLO budget per indicator / loader. v2 will add per-component performance contracts (see `06_CANONICAL_DATA_MODEL.md`, "Non-functional contracts" for the storage-layer equivalent).
- **Mutation testing.** Out of scope.
- **Frontend testing.** Owned by [`18_FRONTEND_ARCHITECTURE.md`](18_FRONTEND_ARCHITECTURE.md) (Vitest unit, Vitest browser-integration with MSW, Playwright e2e + `@axe-core/playwright` accessibility). Out of scope of this document; cross-link only.

## Cross-references

- `08_INDICATOR_AUTHORING.md` — kernel test placement (`tests/unit/`).
- `05_DATA_PIPELINE.md` — `ExpectationSet` Pydantic models that feed Tier 6.
- `03_STORAGE_ABSTRACTION.md` — port contracts that Tier 3 verifies.
- `12_ORCHESTRATION.md` — apply lifecycle that Tier 5 exercises.
- `20_MIGRATION_STRATEGY.md` Phase 8 — per-indicator migration checklist references "kernel-only unit test that does not touch the database" (Tier 2).
