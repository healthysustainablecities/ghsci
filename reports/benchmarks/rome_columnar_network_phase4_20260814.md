# Phase 4 — default cutover and shared network artifacts

Date: 2026-08-14

Decision: **PASS — `columnar_v1` is the default backend**

## Accepted certification exception

The project owner explicitly approved proceeding without the real
high-latitude city fixture required by the original Phase 3 matrix. This is a
documented risk acceptance, not a claim that the missing test was performed.
The synthetic Tromsø-like projection/direction regression remains green, while
the real high-latitude classification remains untested.

All other Phase 3 evidence remains applicable: exact persisted scientific
parity across every available city and all four profiles, deterministic bytes,
6.69×–15.21× p95 speedup, and the Rome memory/spill gates. The historical Phase
3 report remains unchanged so the original NO-GO and its reason are auditable.

## Default and rollback

- `StreetNetworkConfig.builder_backend` and `NetworkLoaderParams.builder_backend`
  now default to `columnar_v1`.
- `legacy_osmnx_xml` remains a fully selectable rollback backend.
- Compatibility fallback remains disabled by default and can only handle the
  two classified missing-runtime failures. It cannot hide corrupt data, empty
  topology, projection failure, parity failure, or resource exhaustion.
- Legacy cache identity does not import or require DuckDB/pyrosm metadata, so a
  missing columnar package cannot break the explicit rollback path.
- The configuration schema, documentation, and committed Las Palmas preview
  provenance were updated together.

## Shared immutable prepared-network cache

The canonical `network_v1` node/edge GeoParquet artifact is now reusable across
projects. The scientific cache key contains:

- prepared-PBF SHA-256;
- normalized final-region and guarded-region geometry SHA-256 values;
- the complete versioned network profile declaration;
- simplification, component-retention, and connection-threshold options;
- target CRS;
- requested backend and fallback policy;
- builder, extractor, loader, OSMnx, DuckDB, pyrosm, and table/geometry runtime
  versions when relevant.

Project, feature, ingestion-run, and region-record identifiers are excluded.
They describe ownership/plumbing, not scientific content. Columnar and legacy
keys remain distinct, so both rollback artifacts may coexist.

With the global cache enabled, identical projects point to one immutable
generation under `cache_dir/prepared_network`. Catalog-backed access provides:

- per-key cross-process build leases and heartbeats;
- private staging followed by fsync and atomic generation rename;
- manifest, size, and SHA-256 verification;
- corruption marking and repaired-generation publication;
- orphan-generation recovery;
- lease-safe retired-generation garbage collection;
- LRU budget enforcement using actual filesystem bytes.

When global caching is disabled or unavailable, publication falls back to the
project's durable artifact root and rebuilds without cross-project reuse. It
never publishes a sentinel that points into disposable scratch storage.

Cache hit/miss/repaired outcomes remain operational performance counters. They
are deliberately not persisted in sentinel content: doing so would turn an
unchanged second apply from `built` to `hit` and incorrectly retire an otherwise
identical feature.

## Canonical and legacy consumer representations

The compact GeoParquet node/edge tables are canonical for both builders.
Columnar construction never allocates XML or NetworkX. Existing consumers that
still require OSMnx reconstruct NetworkX lazily through the single spatial-core
adapter, with a bounded content-addressed in-process cache and a cold-build lock.
Table-native consumer migration remains Phase 5 work.

## Verification

- Focused network/config/cache/schema/contract/integration gate: 134 passed.
- Complete unit suite: 2,008 passed.
- Complete contract suite: 701 passed.
- Targeted Ruff: passed.
- Strict targeted mypy: passed.
- Configuration schema baseline: passed.
- Template preview provenance check: passed after canonical regeneration.
- Git whitespace and pre-commit checks: required before commit.

Adversarial cache coverage proves project-independent keying, backend
separation, cross-project single-build reuse, corruption repair to a new
generation, stable sentinel idempotency, force-refresh behavior, durable
fallback storage, missing-member cleanup, and concurrent-builder isolation.

## Phase 5 boundary

Phase 5 must migrate consumers toward table-native representations and add the
real-user operational envelope: worker budget enforcement, progress and
cancellation, canary selection, rollback automation, dashboards, alerts,
capacity tests, runbooks, and disaster-recovery verification. No Phase 5 work
is included in this commit.
