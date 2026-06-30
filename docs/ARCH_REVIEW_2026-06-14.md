# Architecture & Code-Quality Review — GHSCI

**Date:** 2026-06-14 · **Scope:** whole `src/ghsci/` tree (~29k LOC) · **Posture:** propose-only.

> **Historical snapshot.** Item 12's "Modern/`__legacy` indicator split" is since
> superseded — the catalog was unified into one parameterized 52-slug set with no
> `__legacy` twins. See [`architecture/11_INDICATOR_CATALOG.md`](architecture/11_INDICATOR_CATALOG.md).

This review prioritizes ruthlessly: a handful of high-leverage themes over a long
nitpick list. Severity legend — **High** = architectural risk / should fix;
**Medium** = clear improvement; **Low** = polish. Findings verified against code,
not memory.

---

## 0. Architecture map

```
   HTTP ─▶ api/      routes → services → repositories
   │         errors.py (central RFC9457) · idempotency · region_service · layers_service
   ▼
   orchestration/   resolver (config→plan) · orchestrator (DAG exec) · worker IPC · SSE bus
   │                            │
   ├── loaders/  @source_loader · runner + dag · 9 builtins
   ├── indicators/ @indicator · worker · kernels · 53 slugs
   ▼
   storage/  interfaces (ports) ── duckdb/ (prod) · memory/ (test)

   cross-cutting: settings/ (Pydantic) · roi/ (geometry) · catalog/ · geocoding/ · caching.py
```

Dependency flow is one-directional (api → orchestration → loaders/indicators → storage
ports). No circular dependencies found at module level.

### Preserve (already well-structured)
- **Repository-port pattern** (`storage/interfaces/`) — right-sized, the real enabler of
  DuckDB-now/Postgres-later. Not speculative.
- **resolver ↔ orchestrator split** — pure planning vs pure execution, no back-coupling.
- **Typed errors → one central handler registry** (`api/errors.py` → `app.py`). No
  `HTTPException` scatter. Strong.
- **`transactions.atomic()`** — single audited transaction primitive; correct for the
  spatial extension's process-global state.
- **Indicator kernels** (`indicators/builtins/_kernels.py`) — pure, isolated, reused
  scoring functions. Keep the pattern for new indicators.
- **Disciplined dependency use** — httpx, cachelib, pydantic-settings, ruamel.yaml,
  shapely/pyproj already adopted instead of hand-rolled.

---

## 1. Theme 1 — Parallel adapter implementations (HIGH)

The `memory/` and `duckdb/` adapters re-implement the same **algorithms and validators**,
not just the same storage medium. Heaviest in feature_relationship:

| File | LOC |
|---|---|
| `storage/duckdb/feature_relationship.py` | 1216 |
| `storage/memory/feature_relationship.py` | 736 |

Duplicated across both: the transitive-closure four-case maintenance, `_validate_kind` /
`_reject_self_loop` / `_reject_cycle`, the orphan-retirement sweep, and the
`path_contains_edge` retirement matcher. The same shape repeats in `feature.py`,
`observation.py`, `indicator_result.py`.

**Why it matters:** this is the *riskiest* code in the repo (closure invariants the
scenario system depends on) duplicated across two backends. Tests run on `memory`; prod
runs on `duckdb`. A divergence is a silent prod-only corruption that the test backend
cannot catch.

**Honest nuance (don't over-refactor):** the storage-*touching* halves legitimately
differ and **should** stay separate — that's the adapter pattern working. Verified:
- `_reject_cycle` (duckdb:681) is a SQL `SELECT … FROM …_closure`; the memory version
  walks `self._closure.values()`. Different by necessity.
- closure maintenance is SQL DML vs dict mutation. Different by necessity.

What is safely consolidatable:
- **Pure validators** — `_validate_kind` (duckdb:662) and `_reject_self_loop`
  (duckdb:674) touch no storage; verified logically identical to the memory copies. Move
  to a shared `RelationshipValidator`.
- **The four-case closure algorithm shape** — same case logic both sides, only the
  read/write I/O differs. Extract a storage-agnostic engine that takes fetch/insert
  callbacks.

### Deep-dive: the extraction

Step 1 — **add the cross-adapter byte-equality gate first** (before touching anything):

```python
# a cross-adapter byte-equality regression test
@pytest.mark.parametrize("writes", RELATIONSHIP_SCENARIOS)  # incl. 4-case, cycle, re-apply
def test_relationship_equality(writes):
    mem, duck = make_memory_backend(), make_duckdb_backend()
    for w in writes:
        mem.feature_relationship.bulk_upsert_current_relationships(w)
        duck.feature_relationship.bulk_upsert_current_relationships(w)
    for fid in all_feature_ids(writes):
        assert sorted(mem.feature_relationship.list_descendants_of(fid)) \
            == sorted(duck.feature_relationship.list_descendants_of(fid))
        assert sorted(mem.feature_relationship.list_ancestors_of(fid)) \
            == sorted(duck.feature_relationship.list_ancestors_of(fid))
```

Step 2 — **storage-agnostic algorithm core**:

```python
# storage/_closure_engine.py — NO I/O, pure
class ClosureEngine:
    @staticmethod
    def edges_to_add(parent, child, ancestors_of_parent, descendants_of_child):
        """Return (ancestor, descendant, depth, path) for all four cases."""
        ...

    @staticmethod
    def path_contains_edge(path, parent, child) -> bool:
        return any(path[i] == parent and path[i + 1] == child
                   for i in range(len(path) - 1))

class RelationshipValidator:
    @staticmethod
    def validate_kind(write): ...        # was _validate_kind ×2
    @staticmethod
    def reject_self_loop(write): ...     # was _reject_self_loop ×2
```

Step 3 — each adapter keeps its own `_reject_cycle` and its own fetch/insert, but calls
`ClosureEngine.edges_to_add(...)` and `RelationshipValidator.*`. Net: ~150–250 LOC of the
highest-risk logic stops existing twice, guarded by the byte-equality regression test.

**Recommendation order:** byte-equality regression test → extract validators (cheap, identical) → extract
closure engine (the real win). Apply the same pattern to `observation.py` /
`indicator_result.py` FK-validation + retire-then-insert once proven on relationships.

---

## 2. Theme 2 — Scattered canonical hashing/serialization (MEDIUM)

**14 verified sites** doing `json.dumps(..., sort_keys=True[, default=str])` → hash, with
*inconsistent* `separators`:

```
indicators/registry.py:279      indicators/worker.py:185, 784
catalog/resolution.py:132       geocoding/nominatim.py:103
orchestration/resolver.py:275   api/region_service.py:132
api/etag.py:21                  api/pagination.py:31
loaders/runner.py:591           loaders/_artifact_cache.py:52
loaders/builtins/region.py:306  loaders/builtins/_open_space_def.py:391
```

**Why it matters:** these are not cosmetic — idempotency keys and cache keys *depend* on
this serialization being stable. Two "canonical" encodings of the same dict (one with
`separators=(",",":")`, one without) hash differently. Drift here = silent cache misses or
(worse) idempotency-key collisions.

**Fix:** one helper, replace all 14 callsites.

```python
# ghsci/_hashing.py
def canonical_blob(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()

def canonical_digest(obj: Any) -> str:
    return hashlib.sha256(canonical_blob(obj)).hexdigest()
```

Removes ~14 duplications; centralizes the one thing that must never drift.

---

## 3. Theme 3 — Genuine reinvent-the-wheel (small, clear)

The codebase is disciplined; the real reinvents are few.

### A. Hand-rolled Kahn's topo sort → `graphlib.TopologicalSorter` (MEDIUM)
`loaders/dag.py:88–109` hand-codes Kahn's algorithm (`while ready: … ready.pop(0) …`)
with manual cycle detection (`len(out_order) != len(selected)`). `graphlib` (stdlib since
3.9; project is on 3.12) does this, battle-tested, with `CycleError`. Verified `graphlib`
is imported nowhere today.

```python
from graphlib import CycleError, TopologicalSorter
incoming = {role: set(_spec_of(cls).upstream_loaders) for role, cls in selected.items()}
try:
    order = list(TopologicalSorter(incoming).static_order())
except CycleError as exc:
    raise CycleDetectedError("loader DAG has a cycle",
                             context={"cycle_members": sorted(exc.args[1])}) from exc
return [selected[r] for r in order]
```
**Caveat (verified against current code):** the existing loop does `ready.sort()` for
deterministic *alphabetical* tie-breaking; `graphlib` resolves ties in **insertion
order**. To preserve byte-for-byte determinism, build `incoming` from `sorted(selected)`
keys. Worth confirming no test asserts the exact alphabetical order before swapping.
Removes ~25 LOC of correctness-sensitive code; adds zero dependencies.

### B. Two parallel registries → one generic (MEDIUM)
`loaders/registry.py` and `indicators/registry.py` are the same concept twice — verified
both expose `register / unregister / get / all_specs / __contains__ / __len__ / clear`
over a process-global dict. A generic `Registry[K, V]` base (loader keys by
`(provider, role)` + its extra `by_integration_role` index; indicator keys by `slug` +
`get_spec`/`to_manifest`) removes ~80 LOC of CRUD scaffold and the drift risk. *Moderate*
effort — the loader registry's role-indexing is a real difference, so the base only owns
the dict CRUD, not the indexing.

### C. `canonical_digest` helper — see Theme 2.

### D. Population download has no retry (MEDIUM)
`loaders/builtins/_population_fetch.py::_download_to_cache` makes a single attempt on a
~90 MB fetch; one network blip fails the whole apply. `httpx` (already a dependency)
supports transport-level retries: `httpx.HTTPTransport(retries=3)`. No new dep. (`tenacity`
would be the richer alternative but is **not** currently a dependency — prefer the httpx
transport.)

### Explicitly KEEP as custom (checked — not reinvents)
- `transactions.atomic()` — justified by spatial extension's process-global state.
- `api/idempotency.py` — Stripe-style idempotency-key pattern, **not** a task queue;
  Celery/RQ would be wrong for single-machine v1.
- `orchestration/events.py` SSE bus — in-process pub/sub; `fastapi-sse` is an HTTP
  response streamer, a different layer.
- `geocoding/nominatim.py` retry/throttle — rate-limit + single-flight is policy-coupled
  to Nominatim's usage terms.
- `uploads.py` TOCTOU path validation — security-critical; no library does this.
- `roi/_geometry.py` helpers (`coerce_to_polygonal`, `_auto_utm_crs`, `assert_crs_covers`)
  — domain-specific areal-ROI + metric-CRS rules, thin wrappers over shapely/pyproj.
- `caching.py` `_FailOpen` — thin fail-open wrapper over cachelib; the reliability
  semantic isn't in the library.

---

## 4. Theme 4 — Right-size two mixed-responsibility areas

### A. `indicators/builtins/accessibility.py` (1162 LOC) — extract a pure core (MEDIUM)
Bundles: the Dijkstra/KDTree algorithm (the hardest-to-port code), `accessibility_params_by_slug`
(config→param translation, an orchestration concern), legacy `_interpolate_*` fallbacks,
and the `DESTINATION_CATEGORIES` data table. The core algorithm can't be unit-tested
without dragging in ~500 LOC of surrounding plumbing.

Split:
- `_accessibility_core.py` — pure graph build + bounded multi-source Dijkstra + KDTree.
  No I/O, no config coupling. Testable with hand-coded graphs.
- `_accessibility_config.py` — `DESTINATION_CATEGORIES`, param models.
- `accessibility.py` — the `@indicator` kernels + `accessibility_params_by_slug`, thin.

*Severity Medium not High:* it's stable and correct today; the win is testability of the
algorithm in isolation.

### B. Derived-loader scaffold duplication (MEDIUM)
`loaders/builtins/{poi,open_space,sample_point}.py` repeat a ~100-line pattern: extract
upstream region/grid feature → WKB-hex decode → reproject → build `FeatureWrite` →
`CuratedWriteBatch`. A shared `_upstreams`/geometry helper (decode-WKB, reproject-from-CRS)
removes 20–30 LOC per loader and centralizes the CRS-guard fix-site.

### Leave alone
- `resolver.py` (1435 LOC) — long but cohesive; the static-validation-before-mutation
  phase split is deliberate (documented). Splitting would fragment a coherent flow.
- `errors.py` (504 LOC) — see KEEP list; one `_problem()` helper keeps 22 handlers
  drift-free.

---

## 5. Findings index (with severity)

| # | Severity | Location | Finding |
|---|---|---|---|
| 1 | **High** | `storage/{duckdb,memory}/feature_relationship.py` | Closure algorithm + pure validators duplicated across adapters; riskiest code, prod-only divergence. Extract `ClosureEngine` + `RelationshipValidator`; gate with a cross-adapter byte-equality test. |
| 2 | High (systemic) | `storage/{duckdb,memory}/{feature,observation,indicator_result}.py` | Same adapter-duplication pattern (FK validation, retire-then-insert) across all repos. Apply Theme-1 extraction once proven. |
| 3 | Medium | 14 sites (§2) | Scattered `json.dumps(sort_keys=True)` canonical hashing with inconsistent separators. Centralize in `_hashing.canonical_digest`. |
| 4 | Medium | `loaders/dag.py:88–109` | Hand-rolled Kahn's sort → stdlib `graphlib.TopologicalSorter`. Mind the tie-break determinism caveat. |
| 5 | Medium | `loaders/registry.py`, `indicators/registry.py` | Two parallel registries → generic `Registry[K,V]` base. |
| 6 | Medium | `loaders/builtins/_population_fetch.py` | No download retry → `httpx.HTTPTransport(retries=…)`. |
| 7 | Medium | `indicators/builtins/accessibility.py` | 1162-LOC module mixing pure algorithm + config + legacy + data. Extract pure `_accessibility_core.py`. |
| 8 | Medium | `loaders/builtins/{poi,open_space,sample_point}.py` | Repeated upstream-extract/reproject/WKB scaffold → shared helper. |
| 9 | Medium | `api/routes/{layers,indicators,assets}.py` | Service-layer usage inconsistent (some routes hit repositories directly, some via services). Not yet duplication; document the boundary rule before it drifts. |
| 10 | Low | `loaders/_artifact_cache.py`, `runner.py`, `registry.py` | Subsumed by #3. |
| 11 | Low | `api/pagination.py:30–54` | Hand-rolled base64url cursor; fine as-is, retire if `fastapi-pagination` ever adopted. |
| 12 | Low | docs | Modern/`__legacy` indicator split is correct but undocumented in `indicators/builtins/__init__.py`; add a why-this-exists note for new maintainers. |

---

## 6. Recommended sequence

1. **Cross-adapter byte-equality test** for the relationship adapters (safety net, no behavior change).
2. **`canonical_digest`** helper + replace 14 callsites (cheap, removes a real drift risk).
3. **`graphlib`** swap in `dag.py` (small, stdlib, after confirming the determinism test).
4. **Extract `RelationshipValidator` + `ClosureEngine`** behind the byte-equality test (the High item).
5. Generic **`Registry[K,V]`**, **accessibility core**, **loader scaffold** as follow-ups.
6. Population-fetch **retry** whenever the fetch path is next touched.

Nothing here requires a new dependency except the *optional* later consideration of
`tenacity` (not recommended now — httpx transport retries cover #6).
