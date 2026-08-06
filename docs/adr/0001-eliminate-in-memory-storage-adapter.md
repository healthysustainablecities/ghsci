# 1. Eliminate the in-memory storage adapter; test against ephemeral DuckDB

- **Status:** Implemented (GO) — Phase 2 of the architecture remediation plan, done 2026-06-19
- **Date:** 2026-06-19
- **Deciders:** Rossano (owner), architecture-remediation review
- **Supersedes:** the dual-adapter test posture (`MemoryBackend` + `DuckdbBackend`)

## Context

The storage layer ships two implementations of the repository ports
(`03_STORAGE_ABSTRACTION.md`): the production `DuckdbBackend` and an in-memory
`MemoryBackend` (~3,500 LOC under `src/ghsci/storage/memory/`) used as a fast test
fake. The fake cannot reproduce two DuckDB behaviours it is meant to stand in for,
so the contract tier `pytest.skip()`s on exactly those (the fake-drift smell):

- **WKB parsing** — `test_atomicity_contract.py` skips the invalid-WKB rollback
  test for memory ("memory backend has no WKB parser; failure mode N/A").
- **Transactional rollback** — 4 atomicity tests skip for memory ("rollback
  semantics are duckdb-specific; the in-memory backend mutates dicts directly").

Industry guidance (fake-drift critique; Testing Trophy; Testcontainers) is explicit:
do not hand-roll fakes for transactional/geospatial semantics — use an ephemeral
**real** database. DuckDB is embedded, the production engine, and already used as
`:memory:`/temp-file in-repo, so the ephemeral-real path is cheap. The remediation
plan therefore proposes deleting the fake — but **gated** on this measured spike,
because the real risk is the **test fixture/reset strategy and its wall-clock**, not
the deletion itself.

## Decision drivers

1. `make test-fast` must stay a fast every-commit gate.
2. `make test-pre-merge` (adds the integration tier — the plan's flagged risk) must
   stay acceptable.
3. No drift by construction (single persistence implementation).
4. Right-sized fixtures (a Test Data Builder, not conftest sprawl), function-scoped
   for correctness.

## Considered options

- **(a) `:memory:` via a connection-injecting test factory.** True in-memory, but
  `DuckdbBackend` opens **by path** (`backend.py:49`, `_resolve_global_path`), so this
  needs a new constructor seam accepting already-open connections — and hits the
  "the connection *is* the database" trap (a closed/forked connection drops the DB).
- **(b) Per-test temp-file DuckDB under `tmp_path`.** Function-scoped fresh
  `DuckdbBackend(deployment)` pointed at `tmp_path`, closed in `finally`. **Already in
  use** — every contract + integration test's `duckdb` param does exactly this today.
- **(c) Keep both adapters** behind extracted pure helpers + a cross-adapter
  byte-equality regression test (the NO-GO fallback).

## Spike: measurements

Environment: project `.venv` (DuckDB 1.5.x), single process, warm spatial extension
(extension binary already cached on disk under `~/.duckdb/`). pytest-xdist **not
installed** → everything runs serially.

### Collection (who pays the DuckDB cost today)

| Suite | memory params | duckdb params | non-param | total |
|---|---|---|---|---|
| test-fast (decorator+unit+contract) | 214 | 214 | 1064 | 1492 |
| integration | 57 | 57 | 60 | 174 |

`MemoryBackend` references by tier: decorator **0**, unit **5** (memory-only,
non-parameterized), contract **24** (parameterized `[memory, duckdb]`), integration
**14** (parameterized), e2e **23** (real DuckDB app; memory only as the seeded
`project_backend` in the stub resolver), perf **1** (duckdb-only), cross-adapter
equality test **0**.

### Wall-clock

| Run | Result | Time |
|---|---|---|
| test-fast baseline (mem + duckdb + non-param) | 1480 passed | **71.9s** |
| contract — memory param only (292 tests) | passed | 11.1s (~38 ms/test) |
| contract — duckdb param only (346 tests) | passed | 30.9s (~89 ms/test) |
| integration baseline (113 markered) | 113 passed | **27.1s** |
| integration — duckdb param only (30 tests) | passed | 9.3s (~310 ms/test) |
| integration — memory param only (29 tests) | passed | 2.45s (~85 ms/test) |
| **fresh `DuckdbBackend` create + open project** | global+project migrations + spatial | **~67 ms warm**, ~250 ms cold (once/process) |

### Interpretation

- **The DuckDB cost is already paid.** Contract + integration run the `duckdb` param
  on every CI run today; the `memory` params are the *cheap extras*. Eliminating
  memory **removes** those extras:
  - test-fast contract drops from ~42s (both) to ~31s (duckdb only) → **test-fast ≈ 61s** (from 72s).
  - integration drops the 2.45s memory param → **≈ 24.6s** (from 27.1s).
  Both gates get **faster**, not slower.
- **Per-test fixed overhead is ~67 ms** (warm). Converting the 5 memory-only *unit*
  files + any non-param integration/e2e tests that use `MemoryBackend` directly costs
  ~67 ms each in aggregate — sub-second across the unit tier.
- **Coverage rises:** the 1 WKB + 4 rollback skip-branches become *running* DuckDB
  tests.
- **xdist is an unused lever.** The suite runs serially today; adding `-n auto` would
  amortize the per-test 67 ms across cores, more than offsetting any residual cost.

## Decision — **GO**

Eliminate `MemoryBackend`; test against an ephemeral **temp-file DuckDB** (option b).

- **Form:** per-test `DuckdbBackend(deployment)` under `tmp_path`, **function-scoped**,
  closed in `finally`. Already validated by the existing contract/integration `duckdb`
  fixtures — Phase 2 centralizes that inline fixture into a typed
  `DuckdbTestBackendFactory` + reset helper in `tests/_support/` (no conftest sprawl).
  Option (a) `:memory:` connection-injection is rejected (needless complexity + the
  connection-is-the-database trap).
- **Reset:** function-scoped fresh backend (the correctness default). **No**
  transaction-rollback reset (`atomic()` issues `ROLLBACK` before its outer `BEGIN`,
  `transactions.py`). Session/module reuse is unnecessary at 67 ms/backend.

The GO budget is met: test-fast stays a fast every-commit gate (≈61s, *faster*) and
test-pre-merge stays acceptable (integration ≈25s, *faster*). The migration is
net-positive on wall-clock, coverage, and ~3,500 LOC removed. **Remaining risk is
execution (test conversion), not performance** — so it is sequenced carefully with the
deletion LAST.

## Consequences

**Positive:** one persistence implementation (no drift by construction); the WKB +
rollback skips become real coverage; ~3,500 LOC deleted; faster gates; the
ports/interfaces remain the abstraction guard (PostgreSQL forward seam intact).

**Negative / consciously accepted:** until a PostgreSQL adapter exists there is no
second implementation as a cross-adapter oracle, and no zero-DuckDB test seam. This is
deliberate — a *drifting* oracle is worse than none, and unit tests stay DB-free for
pure domain logic regardless.

## Execution plan (Phase 2 — strict order, deletion LAST)

1. **(Prereq, done)** 1A backend Protocols landed — replaces the MemoryBackend-specific
   port canary with a static `mypy --strict` check.
2. **Relocate `InMemoryDatasetPresetRepository`** out of `storage.memory` — it is
   imported by **both** `MemoryBackend` *and* `DuckdbProjectBackend`
   (`storage/duckdb/backend.py:120`), so deleting the package breaks DuckDB *today*.
   Move to a neutral home (`storage/catalog_registry.py`); repoint both backends.
   **(Hard blocker — must precede deletion.)**
3. **Build a typed `DuckdbTestBackendFactory` + reset helper** in `tests/_support/`
   (option b form above); redirect/remove `StorageManager` `backend_kind="memory"`
   selection (`manager.py:55`).
4. **Migrate tests off `MemoryBackend` in tiers, green at each step:** contract (24,
   drop the `memory` param) → integration (14) → e2e (23). Keep unit DB-free: move the
   5 memory-only unit tests to contract/integration or tiny Protocol stubs.
5. **Watch the seams the fake masked** (characterization): `create_app(MemoryBackend())`,
   startup reconciliation mutating shared state, per-project backend caching,
   filesystem-free delete/reset, API tests assuming no bound `deployment`.
6. **Delete `src/ghsci/storage/memory/**`**; drop memory exports from
   `storage/__init__.py`. The 5 documented skips now run under real DuckDB.
7. **Keep the shared pure helpers** (`_closure_read`, `_batch_resolver`, `_fk`,
   `_relationship_validation`, `scenario_overlay`); confirm the identity-collision
   guard stays in duckdb (`feature.py`). With one adapter, the cross-adapter
   byte-equality regression test is unnecessary.
8. **Update docs** (`15_TESTING.md` tier→backend mapping, `03_STORAGE_ABSTRACTION.md`,
   `02_DATABASE_ARCHITECTURE.md`, `CLAUDE.md`) and finalize this ADR with post-migration
   wall-clock.

## Recommendations surfaced by the spike (orthogonal — not blocking)

*All three implemented 2026-06-19 (post-migration follow-up): pytest-xdist `-n auto`
wired into the unit/contract/integration/e2e make targets (test-fast ≈61s→26s); the
5 stale unmarked tests fixed to their documented default behaviour + gated with
`pytestmark`; the redundant `INSTALL spatial` removed from `MigrationRunner` on the
backend path.*

- **Adopt pytest-xdist** (`-n auto`) for test-fast/pre-merge: an unused lever that
  amortizes the per-test DuckDB cost across cores once memory (the serial-cheap path)
  is gone.
- **Fix the marker-discipline gap:** 5 *unmarked* unit tests fail when collected
  directly and are silently excluded from `make` (which filters by `-m`):
  `tests/unit/test_indicator_decorators_m10_4c.py` (3) and
  `tests/unit/test_resolver_indicator_feasibility.py` (2). They are **stale
  indicator-roster assertions** (e.g. the resolver now also returns a `pop_per_sqkm`
  slug; a Family-1 kernel value is `1.0` not `0.5`) — unrelated to storage. Either add
  the `unit` marker (so CI runs them) and update the assertions, or delete them.
- **De-duplicate the redundant spatial install:** `INSTALL spatial; LOAD spatial;`
  runs in both `open_connection` and `MigrationRunner.__init__` — a small per-backend
  saving once every test pays it.

## Outcome (implemented 2026-06-19)

Executed in order, green at each tier:

1. Relocated `InMemoryDatasetPresetRepository` → `storage/catalog_registry.py`.
2. Added `tests/_support/duckdb_backend.py` (function-scoped temp-file factory) and
   migrated every tier to it — contract (24 files; dropped the `memory` param),
   integration (14), e2e (23), unit (5) — plus deleted the now-moot cross-adapter
   byte-equality regression test and simplified the port
   canaries (1A's Protocols supersede them).
3. Deleted `src/ghsci/storage/memory/**` (19 files, **3,486 deletions**); made
   `StorageManager` DuckDB-only; swept stale prose across src/docs.

**Measured result matched the prediction:** `make test-fast` ≈ contract 348 + (decorator/unit);
`make test-integration` 84 passed; `make test-e2e` 199 passed. `mypy --strict` clean;
ruff clean. The WKB + 4 rollback skips now run under DuckDB (coverage up). One e2e
failure remains — `test_indicator_run_endpoint::test_indicator_listing_reflects_computed_status`
— **pre-existing and backend-independent** (verified failing identically on `main`;
draft-gated `GET /indicators` listing, unrelated to storage), tracked separately.
