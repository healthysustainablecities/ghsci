# GHSCI Remediation Roadmap — Refactors First, Then Launch

> **Historical snapshot (2026-06-14).** Some premises here are since superseded —
> in particular the `__legacy` "never unify" items: the
> indicator catalog was later **unified into one parameterized 52-slug set with
> no `__legacy` twins** (the legacy↔modern method is now a per-slug parameter
> defaulted to the published methodology). See [`architecture/11_INDICATOR_CATALOG.md`](architecture/11_INDICATOR_CATALOG.md).
>
> The legacy-validation apparatus this plan refers to (the Las Palmas
> legacy-validation gate, its test suite, and the earlier cross-adapter
> regression net + the in-memory storage adapter) has since been **removed** —
> there is a single DuckDB adapter. The text below is retained as a record of
> how the closure-table elimination was validated at the time.

## 0. Changelog vs prior version (final review)

This is the **final revised** roadmap after an independent adjudication that verified every load-bearing premise against the real code, workflows, and arch docs. The structure is unchanged (exec summary, guardrails, phased tables, sketches, gotchas, watchlist, DoD, punch-list); the substantive changes are:

**1. Phase 1 REWRITTEN around DELETING the materialized closure table (B1/B2/B3) — the single highest-leverage change.** The original Phase 1 extracted a shared `ClosureEngine` to wrap the parallel memory/duckdb closure algorithm. Adjudication verified decisively that the right move is to **delete the materialized `curated.feature_relationship_closure` table entirely** and recompute transitive reads on read, because:
- The `spatial_containment` hierarchy is only `region→grid_cell→sample_point` — **depth ≤ 2** (matches `06_CANONICAL_DATA_MODEL.md:469`).
- The baseline closure-read methods (`list_descendants_of`/`list_ancestors_of`) have **ZERO production callers** — only contract/integration tests. The real grouping path is `list_relationships_by_kind` (single-level base table) in `worker.py:651` + `aggregate_by_parent`.
- The worker **explicitly rejects** transitive (closure-walk) grouping (`worker.py:617-626`, `_validate_direct_grouping`).
- The scenario subsystem **already recomputes transitive closure on read** via BFS (`scenario_overlay.py:254-257`, `compute_scenario_closure`); **no closure row is ever written with a non-null `scenario_id`** (every `_maintain_closure_on_insert` passes `scenario_id=None`).
- A `WITH RECURSIVE` CTE returns the equivalent depth+path correctly on the project `.venv` DuckDB 1.5.2 (verified live).

So baseline=materialized vs scenario=BFS-recompute were **two strategies for one concept**, and the recompute path is the load-bearing one. Deleting the table makes the prod-only divergence between the two read strategies — the exact risk this whole program exists to neutralize — **structurally impossible** (one algorithm, two thin storage walks unified with the existing scenario BFS). This honors ARCHITECTURE-OVER-PATCHES, REMOVE-DUPLICATION ("prefer deleting a problem over refactoring around it"), and DEPLOYMENT-SIMPLICITY (a depth-2 single-city recursive CTE is sub-ms; the materialized closure is exactly the speculative variable-depth materialization the directives warn against).
  - **UNWIRED ≠ DEAD held the line:** multi-level `grouped_by` (closure-walk) IS a documented, roadmapped capability (`08_INDICATOR_AUTHORING.md:154` ties it to ~30% of the catalog), so the deletion is treated as an **EXPLICIT-DECISION** with mandatory doc updates + a CLAUDE.md note. The recompute-on-read reads return the identical `(ancestor, descendant, depth, path)` records, so the capability is **preserved** — only the implementation strategy changes from materialized to recomputed.
  - Kept the two genuine wins from the original Phase 1: **P1-01** (a regression test net for the closure reads) is now the headline Phase-1 deliverable and the **regression guard for the deletion**; **P1-02** (pure `RelationshipValidator`) survives because validators still gate base-relationship writes.
  - Discarded the now-obsolete **`ClosureEngine` extraction** (P1-03/P1-04/P1-05 of the old plan) — there is no materialized table left to wrap.
  - Reconciled a real **doc-vs-code drift** the original missed (B3): `06_CANONICAL_DATA_MODEL.md:466-467` specifies scenario reads union baseline + scenario-tagged closure rows and `is_removal` shadow rows; the code does none of this. The doc-update step now corrects the spec to match the recompute-on-read reality.

**2. Corrected the FALSE "`pre-merge` label runs the full legacy-validation suite in CI" claim (A1/C1).** Verified against `.github/workflows/ci.yml`: the `pre-merge` job runs **only `make test-integration` (Tier 4)**. The Las Palmas legacy-validation run appeared in **NO** workflow — it was a **MANUAL local gate** the author ran and pasted evidence for. It was **not** added to CI, in keeping with the no-new-CI-stage guardrail.

**3. mypy pin/floor corrections (A3/C4).** `pyproject.toml:67` is `mypy>=1.20.0` — a **FLOOR, not a pin**. P5-02 now changes it to a bounded pin (`mypy>=1.20,<1.21`). CI and local mypy are **already command/config-identical** (`mypy src/ghsci`, strict via `[tool.mypy]`), so the only fixes are dropping `|| true`/`continue-on-error` and removing **BOTH** unpinned `pip install ruff mypy` lines (`ci.yml:45` AND `:73`), not one.

**4. Re-labelled `resolution.py:132` (A2).** Not "ephemeral" — it is a persisted `resolved_sources_json` config-snapshot column, but **SAFE** because it is never hashed (config hash uses `model_dump_json`) and is read back as parsed JSON (whitespace invisible). `etag` is now the only true ephemeral site.

**5. Count + sketch-precision fixes (C3/A4/A5/A6).** `14 canonical-hashing sites` → `13 call sites` (the 14th is a docstring match in `runner.py`, not a call). Corrected the POI hex provenance (`poi.py:582`), dropped the obsolete `ClosureEdge` sketch (B1 deletes it), and removed the non-existent `_build_client` retry-count test reference from P2-02.

**Consciously REJECTED (to avoid over-engineering):**
- **A shared `ClosureEngine` / generic `UpsertEngine`** — refactoring around the riskiest subsystem instead of deleting it. B1 deletes the table; a regression test net guarded the deletion.
- **Generic `Registry[K,V]` base (#5)** — ~15-25 LOC of trivial dunders over the two riskiest lookup tables; rejected (Watchlist §5).
- **A canonical-JSON library (RFC 8785 / orjson) for `_hashing` (B4)** — these are internal content-hash keys that never leave the process; stdlib `json`+`hashlib` is the right altitude; a canonicalization lib would be a speculative new runtime dependency.
- **The #8 derived-loader FeatureWrite helper as a phase step (B5/C6)** — 4 sites × ~7 LOC, the plan's own honest assessment rated it borderline-skippable; demoted to a **default-SKIP** Watchlist entry, with the CRS-corruption guard delivered by a one-line assert/comment at each `sample_point` FeatureWrite site (no new module).
- **Running the heavy Las Palmas legacy-validation in CI** — it stayed a manual local gate, never a CI stage.
- **NO auth/observability/SaaS, NO new runtime dependency, NO new CI stage.**

The refactors-first, **safety-net-before-refactor** discipline is preserved: the regression test net (P1-01) lands FIRST and GREEN on the un-refactored code, proving the recompute reads match today's materialized-closure outputs **before** the table is deleted.

---

## 1. Executive Summary

This roadmap sequences the remediation work into one ordered program with a single guiding principle: **safety nets land before refactors**. The riskiest code in the repo is the FeatureRelationship **closure** machinery — two divergent read strategies (materialized table vs scenario BFS-recompute), a prod-only divergence risk — so the program opens by building a regression test net that must pass GREEN on the *un-refactored* code before any structural change touches storage.

The Phase-1 thesis is now **delete the riskiest subsystem under the protection of a regression test net, unifying baseline transitive reads with the existing scenario BFS** — NOT extract an engine that refactors around it. The materialized `feature_relationship_closure` table is an unused depth-2 premature materialization with zero production readers; deleting it and recomputing transitive reads on read (recursive CTE for duckdb, shared BFS for memory) collapses two divergent strategies into one and makes the closure read-strategy divergence structurally impossible.

From there the work descends in risk: the byte-identical `RelationshipValidator` extraction, then the zero-to-low-risk quick wins (canonical hashing, graphlib swap, population retry), then module right-sizing (accessibility split), then the deployment-readiness gate (fix the failing `ruff format`, make CI mypy mandatory, write the boundary/parked-code rules down). **"Done"** means: every documented gotcha preserved, `make lint` + `mypy --strict` green at every step, the closure table deleted under a proven regression test net, the recompute-on-read reads validated against the deleted materialized closure at real (Las Palmas) scale, and the persistent-key serialization made an explicit reset-or-preserve decision (never a silent invalidation) — with NO auth/observability/SaaS scope added and NO new runtime dependency.

**Two source findings are consciously DECLINED, not delivered** (flagged here so they aren't mistaken for coverage gaps):
- **Finding #5 (generic `Registry[K,V]` base) — REJECTED.** The two registries share only ~6 thin CRUD/dunder methods; `LoaderRegistry` keys by `(provider, integration_role)` with a `by_integration_role` index the DAG depends on, `IndicatorRegistry` keys by slug with `get_spec`/`to_manifest`/`_compute_manifest_hash`. A shared base buys a generic abstraction over the two riskiest lookup tables in exchange for ~15-25 LOC of trivial dunders. This is a deliberate override of a Medium review finding (see Over-Engineering Watchlist §5).
- **Finding #2 retire-then-insert duplication — addressed by GUARD, not extraction.** The FK-validation half of #2 is *genuinely already consolidated* (`_fk.py` + `_shared.validate_feature_ids_exist` + memory `existing_ids` — verified shared). The retire-then-insert duplication across feature/observation/indicator_result is **de-duplicated by a regression net (P1-06), NOT via a shared `UpsertEngine`** — the three identity keys are different domain contracts (see P1-05/P1-06 and Watchlist §5). If the expectation was code extraction, that is under-met *by design* under the no-over-abstract posture.

## 2. Guardrails (Non-Negotiables)

- **Test net before storage refactor.** The closure-read regression net (P1-01) lands FIRST and alone, GREEN against current code. It proves the recompute-on-read reads match today's materialized-closure outputs *before* the table is deleted. If it surfaces a pre-existing divergence, STOP and fix that as its own commit before any structural change — that divergence is exactly the prod-only-corruption risk this program exists to neutralize.
- **`pre-merge` runs Tier-4 integration ONLY; the Las Palmas legacy-validation was a MANUAL local gate.** Labelling a PR `pre-merge` makes CI run the Tier-4 INTEGRATION tier only (`ci.yml` `pre-merge` job → `make test-integration`); Tier-5 is nightly-only. The Las Palmas legacy-validation ran in **NO** CI workflow — it was a manual local gate the author ran before merging the closure-table elimination (P1-03'), and it was never added to CI (in keeping with the no-new-CI-stage guardrail).
- **Canonical hashing must not silently invalidate persistent keys.** The 5 load-bearing-persistent sites (loader idempotency_key, region source_fingerprint, indicator params_hash + input_fingerprint, catalog manifest_hash) require an EXPLICIT reset-or-preserve decision (P3-04). Blindly swapping serializers is forbidden. **Option A (one-time deliberate reset) is the stated default**; Option B is only chosen for a specific key that genuinely must be preserved.
- **`graphlib` swap must be order-equivalent for multi-level DAGs, proven by a test written BEFORE the swap.** Today's `dag.py` does `ready.sort()` *after each step* (per-step alphabetical); `graphlib.TopologicalSorter` breaks ties by *insertion order* and does NOT re-sort as later nodes unlock. These can diverge for diamond/multi-level topologies. A single flat 3-independent-loader test is insufficient (P2-01).
- **`mypy --strict` and `ruff` stay green at every step.** `make type-check` is already clean (0 issues / 191 files); `make lint` is RED today (2 mis-formatted test files) and must be fixed first. CI and local mypy are already command/config-identical (`mypy src/ghsci`, strict via `[tool.mypy] strict=true`) — the only CI fixes are dropping the advisory escape hatches and version-pinning mypy (currently a `>=` floor) before the gate is made mandatory (P5-02).
- **Preserve documented gotchas verbatim:**
  - **sample_point CRS:** sample_point features store in the network's metric CRS, not EPSG:4326. The CRS-corruption guard is a one-line assert/comment at each sample_point FeatureWrite site (no reproject) — see Watchlist §5.
  - **network-graph memoization:** `_build_graph_cached` (in `_network_io`, loaders side) is the sole graph-load path and is untouched by the accessibility split; the pure core only consumes the already-built osmnx graph object.
  - **recompute-on-read path order:** the recursive CTE (duckdb) and BFS (memory) reads must reconstruct `(ancestor, descendant, depth, path)` faithfully — case-4-style `[*ancestor_path, *descendant_path]` semantics (endpoints stay adjacent) must hold so `path_contains_edge` / reachability matches.
  - **The legacy↔modern method is a per-slug parameter, not separate `__legacy` twins** — the catalog is one unified set (the `__legacy` slugs this plan assumed were since removed).
- **No backward-compat shims unless deliberately chosen.** Under the no-back-compat posture, Option A (one-time deliberate reset) is the default for greenfield/disposable state; Option B (a `legacy_blob()` byte-preserver) is only for keys you must preserve.
- **Validate the recompute-on-read reads at real (Las Palmas) scale before merging the closure-table elimination** — the real `region→grid_cell→sample_point` hierarchy at ~4540 cells is only exercised at real scale there, and that run was the proof recompute-on-read matched the materialized closure it replaced. This was a manual local validation, not a CI step.
- **No loader spec edits expected for these refactors.** Per CLAUDE.md rule #5, loader specs change in-PR only when a loader's role/upstreams/params/produced-types change. P2-01 (`dag.py`) is an internal refactor that touches none of those — the loader-spec consistency check must stay GREEN with **zero** spec edits. Absence of spec changes is correct, not an omission.
- **Multi-statement DuckDB writes stay wrapped in `with atomic(self._con):`.** Deleting the closure-maintenance statements must NOT orphan a base-relationship write outside its `atomic()` block or introduce a nested `atomic()` on the same connection (per the CLAUDE.md gotcha). The recompute-read methods are pure SELECTs and need no `atomic()`.

## 3. Phased Plan

Global step-ID scheme: `P1` = storage safety nets + Theme-1 refactor (closure-table elimination + validators), `P2` = quick wins, `P3` = canonical-hashing decision cluster (split out because of the persistent-key trap), `P4` = module right-sizing, `P5` = readiness gate. Dependencies are resolved across plans. All new shared modules (`storage/_relationship_validation.py`, `ghsci/_hashing.py`, `indicators/builtins/_accessibility_core.py`, `_accessibility_config.py`) live under `src/ghsci/` and are therefore covered by `mypy --strict` automatically; none are loaders, so the loader-spec consistency check does not apply.

### Phase 1 — Safety Net + Closure-Table Elimination + Validators (storage)

| ID | Title | Files | Effort | Depends-on | Verified-by |
|----|-------|-------|--------|------------|-------------|
| P1-01 | Closure-read regression net FIRST (identical write sequences → identical descendants/ancestors/depth/path), GREEN on un-refactored code — the regression guard that proves recompute-on-read will match the materialized closure | contract-tier regression test (NEW); shared seed helpers → `tests/_support/relationship_fixtures.py` (NEW) | L | — | `make test-contract` green; any red = a real pre-existing divergence to fix as its own commit |
| P1-06 | Independent latent-divergence regression net for the OTHER two retire-then-insert repos (observation, indicator_result) — the actual #2 win (consolidate by guarding, not abstracting). May land any time after P1-01, in parallel with P1-02 and the closure elimination — **NOT a precondition for the closure work** (it touches neither `feature_relationship.py` nor the closure paths). | contract-tier regression test | M | P1-01 | `make test-contract`; each new scenario green on current code; any red = a real latent divergence to fix as its own commit |
| P1-02 | ✅ DONE — Extract pure validators (`validate_kind`, `reject_self_loop`) as free functions in `_relationship_validation.py`; both adapters call them; duplicated methods deleted. **Refinement vs original plan: `path_contains_edge` was NOT extracted** — it is closure-retirement logic that P1-03' deletes outright, so extracting it now only to delete it next is churn (honest-over-engineering). Class `RelationshipValidator` reduced to two free functions (no state → no class). | `src/ghsci/storage/_relationship_validation.py` (NEW); `storage/duckdb/feature_relationship.py`; `storage/memory/feature_relationship.py`; `tests/unit/storage/test_relationship_validation.py` (NEW) | S | P1-01 | ✅ Tier-2 unit tests (9, happy + each raise branch); P1-01 + full contract tier re-run GREEN (600 passed); `atomic()` boundaries unchanged; `mypy --strict` 192 files clean; `make lint` clean |
| P1-03' | **Eliminate the materialized closure.** DELETE `curated.feature_relationship_closure` + all closure-maintenance machinery; reimplement `list_descendants_of`/`list_ancestors_of` as RECOMPUTE-ON-READ (duckdb recursive CTE / memory BFS sharing the scenario walk) | NEW forward migration retiring the table; `storage/duckdb/feature_relationship.py`; `storage/memory/feature_relationship.py`; `migrations/v1/.../0003_*.sql` (or new migration — see step note); the P1-01 regression net (re-run + rollback scenario) | L | P1-01, P1-02 | Tier-2/3: P1-01 regression net GREEN against the recompute reads (descendants/ancestors/depth/path + max_depth filtering); rollback scenario (mid-batch raise after a successful first edge → no partial rows); `with atomic(self._con):` boundaries verified (base-relationship retire-then-insert stays inside one block, no nested atomic; recompute reads are pure SELECTs); **recompute-on-read validated at real (Las Palmas) scale before merge**; PR labelled `pre-merge` so CI runs the Tier-4 integration tier |
| P1-04' | **Doc reconciliation (the explicit-decision requirement)** — update the arch docs + CLAUDE.md to remove the materialized closure and document recompute-on-read; reconcile the scenario doc-vs-code drift (B3) | `06_CANONICAL_DATA_MODEL.md`; `01_TERMINOLOGY.md`; `08_INDICATOR_AUTHORING.md`; `14_SCENARIO_ARCHITECTURE.md`; `20_MIGRATION_STRATEGY.md`; `CLAUDE.md` | M | P1-03' | N/A (docs); covered transitively by the P1-01 + P1-03' regression net |
| P1-05 | DECISION GATE on finding #2: FK-validation is ALREADY consolidated (`_fk.py` + `_shared.validate_feature_ids_exist` + memory `existing_ids`); reject a generic retire-then-insert/UpsertEngine — record the classification (no code change). Independent of the closure decision. | `src/ghsci/storage/_fk.py`; `storage/duckdb/_shared.py`; `storage/memory/{observation,feature,indicator_result}.py` (read-only) | S | P1-03' | N/A — produces the safe-delete \| keep \| decision classification |

**P1-01 sketch (the net):**
```python
@pytest.mark.contract
@pytest.mark.parametrize('scenario', RELATIONSHIP_SCENARIOS, ids=[s.id for s in RELATIONSHIP_SCENARIOS])
def test_relationship_closure_reads(scenario, tmp_path):
    mem = _open_memory(); duck = _open_duckdb(tmp_path)
    mem_fids = _seed(mem, scenario.n_features); duck_fids = _seed(duck, scenario.n_features)
    for batch in scenario.batches:
        rel_mem = mem.feature_relationship; rel_duck = duck.feature_relationship
        for repo, fids in ((rel_mem, mem_fids), (rel_duck, duck_fids)):
            writes = batch.build(fids)
            if batch.raises:
                with pytest.raises(batch.raises): repo.bulk_upsert_current_relationships(writes)
            else:
                repo.bulk_upsert_current_relationships(writes)
    for i in range(scenario.n_features):
        # normalize by POSITION index, not raw UUID (backends mint different ids)
        assert _norm(rel_mem.list_descendants_of(mem_fids[i], ...)) == _norm(rel_duck.list_descendants_of(duck_fids[i], ...))
        assert _norm(rel_mem.list_ancestors_of(...)) == _norm(rel_duck.list_ancestors_of(...))
        # also assert closure_depth metadata + max_depth filtering match
```
`RELATIONSHIP_SCENARIOS` covers every distinct branch: (1) single edge; (2) two/three-step chains; (3) diamond cross-product; (4) re-parent retirement cascade; (5) idempotent re-apply; (6) self-loop → `CycleDetectedError`; (7) cycle A→B→A; (8) orphaning re-apply endpoint-validity sweep; (9) `network_proximity` → NO transitive containment rows; (10) **intra-batch dependency A→B AND B→C in ONE call (forces the duckdb intra-batch overlap path — mandatory; the recompute reads must reconstruct the same depth+path the materialized slow path would have produced)**; (11) `euclidean_proximity` → many-to-many, NO closure rows. **STATUS: implemented + GREEN on the un-refactored materialized-closure code (11 scenarios in the contract-tier regression test, reusing shared seams in `tests/_support/relationship_fixtures.py`).** *Finding:* mid-batch rollback was intentionally NOT a cross-backend scenario — the memory backend is **documented non-transactional** (`storage/memory/__init__.py` "Transactional asymmetry": deepcopy rollback is "no production-correctness benefit"), so a batch raising after a valid edge leaves partial state in memory by design. The duckdb `atomic()` boundary for that case is already guarded duckdb-specifically by `test_atomicity_contract.test_relationship_write_rolls_back_closure_on_cycle_in_batch` (skips on memory), so P1-03' relies on that existing test, not a cross-backend scenario.

This net runs GREEN on the un-refactored (materialized-closure) code FIRST, then must stay GREEN after P1-03' replaces the materialized reads with recompute-on-read — that equality is the proof the deletion is behaviour-preserving.

**P1-02 sketch (pure validators):**
```python
# storage/_relationship_validation.py
def validate_kind(write: RelationshipWrite) -> None:
    if write.relationship_kind == 'spatial_containment':
        if write.relationship_metric is not None or write.distance_m is not None:
            raise PreconditionFailedError('spatial_containment carries no metric/distance')
    elif write.relationship_metric is None:
        raise PreconditionFailedError(f'{write.relationship_kind} requires relationship_metric')

def reject_self_loop(write: RelationshipWrite) -> None:
    if write.parent_feature_id == write.child_feature_id:
        raise CycleDetectedError('self-loop attempted', context={'feature_id': str(write.parent_feature_id)})

def path_contains_edge(path: list[object], parent: object, child: object) -> bool:  # type-agnostic (==); UUID and str paths
    return any(path[i] == parent and path[i+1] == child for i in range(len(path)-1))
```

**P1-03' sketch (recompute-on-read descendants — duckdb recursive CTE):**
```sql
-- list_descendants_of(root, kind, max_depth)  — baseline (scenario_id IS NULL) branch
WITH RECURSIVE walk(ancestor, descendant, depth, path) AS (
    SELECT parent_feature_id, child_feature_id, 1,
           [parent_feature_id, child_feature_id]
    FROM curated.feature_relationship
    WHERE parent_feature_id = ? AND relationship_kind = ? AND scenario_id IS NULL AND retired_at IS NULL
  UNION ALL
    SELECT w.ancestor, r.child_feature_id, w.depth + 1,
           list_append(w.path, r.child_feature_id)
    FROM walk w
    JOIN curated.feature_relationship r
      ON r.parent_feature_id = w.descendant
     AND r.relationship_kind = ?  AND r.scenario_id IS NULL AND r.retired_at IS NULL
    WHERE (? IS NULL OR w.depth + 1 <= ?)            -- max_depth filter
      AND NOT list_contains(w.path, r.child_feature_id)   -- cycle guard
)
SELECT ancestor, descendant, depth, path FROM walk;
```
`list_ancestors_of` is the mirror (seed on `child_feature_id = ?`, walk parents). Verified working on the project `.venv` DuckDB 1.5.2 for the `region→grid_cell→sample_point` shape (returns correct depth+path).

**P1-03' sketch (recompute-on-read — memory BFS, shared with the scenario path):**
```python
# storage/memory/feature_relationship.py
def list_descendants_of(self, root, kind, max_depth=None, scenario_id=None):
    if scenario_id is not None:
        return self._scenario_overlay.compute_scenario_closure(root, kind, scenario_id, direction='down', max_depth=max_depth)
    # baseline: SAME traversal as the scenario path, over the base (scenario_id is None) edge set
    return self._bfs_closure(root, kind, direction='down', max_depth=max_depth, edges=self._base_edges(kind))
```
`_bfs_closure` is the single in-memory walk that both baseline and scenario use: it returns kind-free `(ancestor, descendant, depth, path)` records, and the read method re-attaches the queried `relationship_kind` and synthesizes the `RelationshipRow` (mirroring `compute_scenario_closure`'s existing row synthesis at `scenario_overlay.py:444-469`). Cycle-guard via `child not in path`; depth via `depth + 1`; path via `[*parent_path, child]`.

**What gets DELETED in P1-03' (the closure-maintenance machinery):**
- the `curated.feature_relationship_closure` table (new forward migration retiring it — see migration note);
- duckdb: `_maintain_closure_on_insert`, `_add_closure_entry`, the four bulk closure cases, the bulk closure `UPDATE`s, the slow-path closure half, `_retire_closure_for_edges`, the closure endpoint-validity sweep;
- memory: the `_closure` dict, `_ClosureEntry`, `_render_closure`, `_maintain_closure_on_insert`.
- `_reject_cycle` becomes a read-time reachability check on the BASE table (CTE/BFS), not a closure SELECT.

**Migration note (P1-03'):** add a **new forward migration** retiring `curated.feature_relationship_closure` (per the additive-migration discipline — do NOT edit `0003` in place). If the v1 migrations are still pre-release and rewritable as a single baseline, removing the table from `0003` directly is acceptable instead — **state which** in the PR. The base `feature_relationship` table and the FK-dropped integrity pattern (`bulk_upsert_current_relationships` validating ids) are unchanged.

**P1-04' — doc reconciliation (the explicit-decision requirement):** update, in the same PR series:
- `06_CANONICAL_DATA_MODEL.md` — remove the `feature_relationship_closure` section (§434-471); reconcile the scenario-closure subsection (§464-471, esp. 466-467's "scenario reads union baseline + scenario-tagged closure rows and respect `is_removal` shadow rows" claim) by stating plainly: *"transitive reads (baseline AND scenario) are RECOMPUTED ON READ (recursive CTE for baseline / shared BFS for scenario over the effective overlay edge set); the materialized closure table and the scenario-tagged-closure-row + `is_removal`-shadow-row design were never implemented and are removed from the spec."* Delete the now-false performance-budget rows referencing the closure table (776/791/794) and replace with a recompute-on-read budget at depth-2 single-city scale (sub-ms recursive CTE).
- `01_TERMINOLOGY.md:24` — update the closure term to recompute-on-read.
- `08_INDICATOR_AUTHORING.md:154` — multi-level `grouped_by` now reads via recursive-CTE/BFS, not a materialized table; **capability preserved, strategy changed** (do not imply the feature is removed).
- `14_SCENARIO_ARCHITECTURE.md` — align with `scenario_overlay.py`'s recompute-on-read reality.
- `20_MIGRATION_STRATEGY.md:78` — update the closure reference.
- `CLAUDE.md` — add: *"the Joe-Celko materialized closure was removed as an unused depth-2 premature materialization; transitive reads recompute on read (recursive CTE / shared BFS), unified with the scenario path."*

**Sequencing (Phase 1):** Strict and non-negotiable — **P1-01 alone first** (the regression guard, GREEN on un-refactored materialized-closure code). Then **P1-02** (cheap, byte-identical validator extraction). Then **P1-03'** (the headline deletion + recompute-on-read, behind the proven net; PR labelled `pre-merge`; recompute-on-read validated locally at real scale). Then **P1-04'** (doc reconciliation). **P1-06 is independent** — it nets the OTHER two repos (observation, indicator_result) and may land any time after P1-01, in parallel with P1-02 / the closure work; it is NOT a precondition for the closure elimination. **P1-05** is the decision gate correcting #2's overstatement and depends only on the closure work having settled.

### Phase 2 — Quick Wins (independent, zero-to-low risk)

| ID | Title | Files | Effort | Depends-on | Verified-by |
|----|-------|-------|--------|------------|-------------|
| P2-01 | Replace hand-rolled Kahn in `dag.py` with `graphlib.TopologicalSorter`, preserving deterministic order — **gated on a multi-level order-equivalence test written first** | `src/ghsci/loaders/dag.py`; `tests/unit/test_loader_dag.py` | M | — | (1) confirm no consumer/test asserts exact order; (2) NEW multi-level-DAG order-equivalence test vs CURRENT impl, captured BEFORE swap; then swap; `make test-fast` |
| P2-02 | Add httpx transport retries (`retries=3`, connect-only) to population `_download_to_cache` | `src/ghsci/loaders/builtins/_population_fetch.py`; `tests/unit/test_population_fetch.py` | S | — | monkeypatched ConnectError-then-success (asserts retry); happy-path MockTransport 200; GHSL 404-skip test green; redirect test |

**P2-01 — REQUIRED order-equivalence procedure (do these IN ORDER):**
1. **Confirm nothing depends on exact order.** Grep the suite for any assertion on the emitted loader chain order (the review flagged this as an open question — confirm before touching). If a consumer *does* depend on per-step-alphabetical order, that constraint is now a hard requirement on the graphlib mapping.
2. **Capture the current output FIRST.** Before the swap, add a test that runs the *existing* Kahn implementation over **multi-level / diamond topologies** (not just flat independents) and records the emitted order as the golden expectation:
   - flat: 3 independent no-upstream loaders in reverse-alpha input → assert alphabetical output;
   - **chain:** A→B→C→D;
   - **diamond:** A→{B,C}→D (B and C both unlock at the same level — this is where per-step `ready.sort()` and graphlib insertion-order tie-break can diverge);
   - **multi-level wide:** two independent roots each fanning into a shared mid-level then a sink.
3. **Then swap** and assert byte-identical order against the captured golden for every topology above. If graphlib's insertion-order tie-break cannot reproduce the per-step-re-sorted order for a topology AND step 1 found a real consumer, keep an explicit post-pass re-sort; if step 1 found NO consumer, document that exact emitted order is not a contract and accept graphlib's order.

**P2-01 sketch (graphlib swap, preserve tie-break):**
```python
incoming = {role: set(_spec_of(selected[role]).upstream_loaders) for role in sorted(selected)}
try:
    order = list(TopologicalSorter(incoming).static_order())
except graphlib.CycleError as exc:
    raise CycleDetectedError('loader DAG has a cycle', context={'cycle_members': sorted(exc.args[1])})
return [selected[r] for r in order]
```
Build the predecessor map iterating `sorted(selected)` keys so graphlib's insertion-order tie-break reproduces today's INITIAL alphabetical ready set. **Caveat (the tested hazard above): graphlib does NOT re-sort as later nodes unlock, so for multi-level/diamond DAGs the emitted order may differ from today's per-step `ready.sort()`** — the step-2 multi-level test is what proves equivalence (or surfaces a real, harmless divergence). Keep the closure-walk and `_spec_of` unchanged.

**P2-02 sketch (population retry):**
```python
transport = httpx.HTTPTransport(retries=3)
with httpx.Client(transport=transport, follow_redirects=True, timeout=timeout) as client:
    with client.stream('GET', url) as response:
        ...  # unchanged 404/allow_missing + non-200 + chunked-write body
```
MOVE `follow_redirects` and `timeout` from the old `stream()` call (`_population_fetch.py:184-185`) onto the Client or WorldPop/GHSL 30x redirects break (they redirect to the actual file). `_download_to_cache` (`:167`) currently does an inline `import httpx` + `httpx.stream(...)`; there is NO `_build_client` helper — if a named factory is wanted the implementer MAY add `_build_client(timeout) -> httpx.Client` and assert `transport.retries`, but the plan does not require it. `HTTPTransport(retries=N)` retries ONLY connection-establishment failures — the correct conservative scope (partial-body already protected by `.part` + atomic rename). NO tenacity, NO 5xx/read-timeout retry, NO backoff policy.

**Sequencing (Phase 2):** P2-01 and P2-02 are fully independent and can land in parallel, and both are independent of Phase 1 (may run in parallel with Phase-1 steps). Neither adds a dependency.

### Phase 3 — Canonical-Hashing Cluster (split out: the persistent-key trap)

| ID | Title | Files | Effort | Depends-on | Verified-by |
|----|-------|-------|--------|------------|-------------|
| P3-01 | Add `ghsci/_hashing.py` — ONE canonical helper (`separators=(",",":")`, `default=str`); wire nothing yet | `src/ghsci/_hashing.py` (NEW); `tests/unit/test_hashing.py` (NEW) | S | — | Golden-bytes test locking separator form; `default=str` round-trip (Path/UUID/tuple); idempotence; new module passes `mypy --strict` (fully-annotated generics) |
| P3-02 | Migrate the 6 ALREADY-`(",",":")` sites (byte-identical) | `loaders/_artifact_cache.py`; `geocoding/nominatim.py`; `orchestration/resolver.py`; `api/region_service.py`; `api/pagination.py`; `loaders/builtins/_open_space_def.py` | M | P3-01 | `make test-fast`; per-callsite assertion new digest == captured pre-migration literal |
| P3-03 | Migrate the no-separator sites: etag (TRUE ephemeral) + `resolved_sources_json` (persisted-but-not-a-key — whitespace-only byte change, safe) | `src/ghsci/api/etag.py`; `src/ghsci/catalog/resolution.py` | S | P3-01 | etag behavioral tests (304/200); grep for `resolved_sources_json` string fixtures AND regenerate any stored-snapshot fixture asserting its exact byte form; `make test-fast` + `test-contract` |
| P3-04 | DECISION GATE: the 5 LOAD-BEARING-PERSISTENT no-separator sites — pick Option A (deliberate one-time reset, **the default**) or Option B (`legacy_blob()` byte-preserver, only for a key that must be preserved) and STATE IT | `loaders/runner.py`; `loaders/builtins/region.py`; `indicators/worker.py`; `indicators/registry.py` | M | P3-01, P3-02 | Grep tests for hardcoded idempotency_key/input_fingerprint/manifest_hash literals → regenerate under project `.venv`; behavioral tests green; `make test-fast` + `test-contract` |

**P3-01 helper:**
```python
def canonical_blob(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
def canonical_digest(obj) -> str:
    return hashlib.sha256(canonical_blob(obj)).hexdigest()
```
Two stdlib lines on purpose — see Watchlist §5 (NO canonicalization library).

**`resolved_sources_json` (P3-03) — why it is SAFE despite being persisted:** `catalog/resolution.py:132`'s output IS persisted (a `JSON NOT NULL` column in the immutable config snapshot, `migrations/v1/global/0001_orchestration.sql:55`, written at `project_config.py` and read back). It is **NOT** a hash input — the config hash uses a different serializer (`hash_project_config` → `model_dump_json`) — and it is read back as **parsed JSON**, so the `(",",":")` whitespace change is semantically invisible. The risk is only a stored-snapshot **test fixture** that asserts the exact byte form: grep for those and regenerate them.

**P3-04 — the two options (choose explicitly, never swap silently):**
- **Option A (DEFAULT — recommended for greenfield/disposable state):** treat the swap as a DELIBERATE one-time cache/idempotency reset — first apply opens fresh ingestion_runs, first indicator run recomputes once, catalog re-syncs once (content-identical), all self-healing under no-back-compat. Migrate all 5 to `canonical_digest` and add a PR/CHANGELOG note "one-time idempotency+catalog reset." **This is the stated default** — the cache and idempotency state are disposable and self-healing, so a one-time reset costs one recompute and avoids carrying a second serializer indefinitely.
- **Option B (preserve bytes — pick ONLY for a specific key that genuinely must be preserved):** add `legacy_blob()` = `json.dumps(obj, sort_keys=True, default=str)` (today's exact no-separator form) and point that key at it; centralizes code without changing the persistent key. Add a golden-bytes test per preserved site. **Do not adopt Option B wholesale just to avoid one recompute** — two canonical forms is itself a mild smell (see Watchlist §5).

The 5 sites are verified load-bearing: `runner.py:591` (loader idempotency_key on ingestion_run), `region.py:306` (region source_fingerprint feeding that key), `worker.py:185` (indicator params_hash), `worker.py:784` (indicator input_fingerprint = the duplicate-run guard), `registry.py:279` (manifest_hash persisted in `catalog.indicator_catalog_sync`).

**Sequencing (Phase 3):** P3-01 → P3-02 (byte-identical) → P3-03 (etag ephemeral + `resolved_sources_json` safe) → P3-04 (decision gate, its own clearly-labelled PR). The riskiest serialization change (the 5 persistent sites) is correctly isolated behind P3-04 and never bundled with the byte-identical migrations. **Registry unify (#5) is SKIPPED** — see Over-Engineering watchlist.

### Phase 4 — Module Right-Sizing (independent of Phases 1–3)

#### accessibility.py three-way split (#7)

| ID | Title | Files | Effort | Depends-on | Verified-by |
|----|-------|-------|--------|------------|-------------|
| P4-01 | Characterization snapshot: confirm `test_accessibility_producers.py` (30+ tests) + impl_ref-resolves test are the green baseline (no prod change) | `tests/unit/test_accessibility_producers.py` (read-only) | S | — | Baseline pass count recorded; `test_every_spec_implementation_ref_resolves_to_a_callable` green |
| P4-02 | Extract `_accessibility_core.py` — pure graph/Dijkstra/KDTree/interpolation, zero I/O, zero config | `src/ghsci/indicators/builtins/_accessibility_core.py` (NEW); `accessibility.py` | M | P4-01 | Baseline re-run; NEW `test_accessibility_core_has_no_io_imports` (no `_network_io`/`settings`/`idl` import); new module passes `mypy --strict` (fully-annotated generics) |
| P4-03 | Extract `_accessibility_config.py` — `DESTINATION_CATEGORIES` + `_DestSpec` + param models + `_DENSITY_PRODUCERS` + `_CURATED_CRS` (no ProjectConfig import) | `src/ghsci/indicators/builtins/_accessibility_config.py` (NEW); `accessibility.py` | S | P4-02 | Baseline + `test_accessibility_pipeline_config.py` + `test_resolver_uses_raster_grid_chain.py`; `test_destination_categories_cover_all_8_distance_producers` |
| P4-04 | Slim `accessibility.py` to the kernel layer; VERIFY implementation_ref invariant holds | `src/ghsci/indicators/builtins/accessibility.py` | S | P4-03 | Full Tier 1+2 + `test_every_spec_implementation_ref_resolves_to_a_callable` + the impl_ref test + the loader-spec consistency check (stays GREEN, no spec edits) |

What stays in `accessibility.py` (kernel layer, ~450 LOC down from 1162): `_routing_structures`, `_RoutingCtx`, `_prepare_routing`, `_load_sample_points`, `_filter_destinations`, `_matches_predicate`, `_distance_kernel`, `_null_row`, `_make_distance_producer`, the density memo (`_DENSITY_PER_SAMPLE_CACHE`, `_density_per_sample`, `_density_kernel`), `_make_density_producer`, the `_REGISTERED` tuple, `accessibility_params_by_slug`, `__all__`. **Hard constraint:** `_make_distance_producer`/`_make_density_producer` MUST keep setting `_kernel.__module__ = __name__` and `globals()[slug] = _kernel` INSIDE `accessibility.py` so implementation_ref stays `ghsci.indicators.builtins.accessibility:<slug>`. Re-export moved symbols from `accessibility.py` (`__all__` unchanged) so resolver.py + the 3 test modules need no import churn.

> **#8 (derived-loader FeatureWrite helper) is consciously NOT a phase step** — see Over-Engineering Watchlist §5. It is 4 sites × ~7 LOC the prior plan itself rated borderline-skippable; the CRS-corruption guard is delivered by a one-line comment/assert at each `sample_point` FeatureWrite site, not a new module.

**Sequencing (Phase 4):** Within #7: P4-01 → P4-02 → P4-03 → P4-04 as ONE PR (re-export shims keep all caller imports stable). It is fully independent of Phases 1–3 and needs no new dependency.

### Phase 5 — Readiness Gate (code-quality / shippability polish)

| ID | Title | Files | Effort | Depends-on | Verified-by |
|----|-------|-------|--------|------------|-------------|
| P5-01 | Fix the failing lint gate (2 mis-formatted test files) — the ONLY hard shippability failure today | `tests/integration/test_resolver_uses_raster_grid_chain.py`; `tests/unit/test_region_loader_unit.py` | S | — | `make lint` prints "All checks passed!" exit 0; `make type-check` already clean |
| P5-02 | **Change the mypy FLOOR to a bounded PIN in `[test]` and remove BOTH unpinned `pip install ruff mypy` lines FIRST**, then promote mypy from advisory to mandatory in CI | `pyproject.toml`; `.github/workflows/ci.yml` | S | — | (1) `[test]` extra changes `mypy>=1.20.0` (a FLOOR) to a bounded pin (e.g. `mypy>=1.20,<1.21`); BOTH bare `pip install ruff mypy` lines (`ci.yml:45` AND `:73`) removed so `.[test]` is authoritative in every job; (2) THEN drop `|| true` + `continue-on-error: true` (`ci.yml:83-84`); deliberate type error on throwaway branch → CI `lint-and-type-check` red, then revert. CI and local mypy are already the identical command/config (`mypy src/ghsci`, strict via pyproject) — no command change needed |
| P5-03 | Document the API service-layer boundary rule (#9) — the consistency win is a written rule, not new code | `docs/architecture/17_API_DESIGN.md`; `src/ghsci/api/__init__.py` | S | — | Doc/docstring change; no runtime test |
| P5-04 | OPTIONAL: relocate `layers.py` freshness helpers (`_freshness`, `_built_hash`, `_current_config_hash`, `_snapshot_hash`, `_last_run_payload`) into `layers_service.compute_data_state(...)` — only if team accepts P5-03's rule | `api/routes/layers.py`; `api/layers_service.py` | M | P5-03 | Existing data_state transition tests unchanged; NEW unit test on the failed-loop-guard branch |
| P5-05 | Pagination (#11): confirm keep-as-is, add one-line retire-if docstring note | `src/ghsci/api/pagination.py` | S | — | Doc-only; existing cursor round-trip + version-rejection tests |
| P5-06 | Legacy/modern indicator method (#12): add the why-this-exists docstring (the legacy↔modern method is a per-slug parameter, not separate slugs) | `src/ghsci/indicators/builtins/__init__.py` | S | — | Doc-only; the legacy/modern method tests already enforce it |
| P5-07 | GridLoader unwired-not-dead: add the "STATUS: registered + tested, no resolver apply-path, kept-pending-decision" class-docstring banner (do NOT delete) | `src/ghsci/loaders/builtins/grid.py`; `loaders/builtins/__init__.py` | S | — | Doc-only; existing GridLoader unit tests stay as the guard |
| P5-08 | Minor route consistency: inline the discarded `apply_in_flight_run(...)` guard in assets/indicators (keep named binding only in layers where the value is consumed) | `api/routes/assets.py`; `api/routes/indicators.py` | S | — | Existing 409 pipeline_running tests unchanged; error contract untouched |

**P5-02 — why the pin is a REQUIRED precondition (not a contingency):** `pyproject.toml:67` is `mypy>=1.20.0` — a **FLOOR, not a pin**; `>=` lets pip upgrade to any future version. CI runs `pip install -e .[test]` (the floor) and ALSO `pip install ruff mypy` (unpinned, twice — `ci.yml:45` AND `:73`), which upgrades mypy to whatever is latest. Local is mypy 1.20.2 and clean. The moment the gate is made mandatory, a *newer* mypy can introduce new `--strict` errors and turn the gate RED on an unrelated mypy bump. So **changing the floor to a bounded pin in `[test]` AND removing BOTH redundant bare installs** must happen **before** flipping `continue-on-error` off — otherwise step 2 can immediately break CI. CI and local invoke the identical command (`mypy src/ghsci`, strict via `[tool.mypy]`), so the only behavioural change is removing the advisory escape hatches. This is ordered as the first half of P5-02, not a footnote.

**P5-03 rule (the #9 win, written down):**
> **RULE — extract a service module when the route does NON-TRIVIAL domain work; let routes call repositories directly for trivial reads.** A route needs a `*_service.py` when it does ANY of: (a) multi-step geometry / external-IO orchestration (region_service: ROI resolve + buffer + geocode + disk cache + temp-file staging); (b) response assembly that joins multiple repositories / computes derived values (layers_service: feature-count ∩ registry join + server-side choropleth quantiles + transport promotion). Otherwise the route may read repositories directly — a single `repo.method()` + Pydantic mapping is NOT a service (projects list/draft/delete, assets inventory, current-region read, indicators list).

**Sequencing (Phase 5):** P5-01 first and alone (unblocks a clean CI run, zero coupling). P5-02 right after — **but its mypy floor→pin half + the two-bare-install removals land before the gate is flipped mandatory** (high value-per-effort; strict gate already passes locally so CI is the only place it can regress unnoticed). From here the `make type-check` gate is HARD in CI — run `make type-check` locally before pushing every extraction PR. P5-03/P5-05/P5-06/P5-07/P5-08 are mutually independent S-effort docs/cleanup — land as one small PR (P5-03 articulates the rule before P5-04 acts on it). P5-04 is the only non-trivial refactor and is explicitly OPTIONAL — gate on team appetite for churn; if skipped, P5-03's written rule still delivers the #9 outcome. **Hard-required work to be "green and shippable": P5-01 alone.**

## 4. Consolidated GOTCHAS / Traps

**The persistent-key serialization trap (core hazard, P3).** Of the **13 canonical-hashing call sites** (a 14th `json.dumps` match in `runner.py` is a docstring, not a call): 6 ALREADY pass `separators=(",",":")` and migrate byte-identically (artifact_cache:52, nominatim:103, resolver:279, region_service:132, pagination:31, open_space_def:391). 7 OMIT separators — of those, **etag:21 is TRUE ephemeral** (recomputed per request, self-heals) and **resolution:132 (`resolved_sources_json`) is persisted-but-not-a-key** (a config-snapshot JSON column, but SAFE: never hashed — config hash uses `model_dump_json` — and read back as parsed JSON so whitespace is invisible; only risk is a stored-snapshot test fixture asserting its exact bytes — regenerate those). The remaining **5 are LOAD-BEARING-PERSISTENT**: `runner.py:591` (loader idempotency_key on ingestion_run), `region.py:306` (region source_fingerprint feeding that key), `worker.py:185` (indicator params_hash), `worker.py:784` (indicator input_fingerprint, the duplicate-run guard), `registry.py:279` (manifest_hash persisted in `catalog.indicator_catalog_sync`). Blindly swapping all 13 silently invalidates every cache entry / idempotency record / catalog-sync hash. Choose Option A (deliberate reset — the DEFAULT) or B (`legacy_blob()`, only for a key you must preserve) explicitly (P3-04). Verify the migration touches exactly the 13 enumerated lines and no new `json.dumps(sort_keys=)` site was added since the audit. Grep tests for hardcoded literal hashes first; regenerate under the project `.venv` (DuckDB 1.5.2+), not framework python.

**The etag reformat is ephemeral but causes one 304→200 miss (P3-03).** `etag.py` reformats the response body bytes, and the body is BOTH the etag input AND the returned content. The etag is recomputed per request and self-heals, so it is correctness-safe — but a client/proxy holding a *prior* etag gets a one-time 304→200 cache miss on the first request after deploy. Benign and self-healing; note it in one line in the PR.

**Storage closure-elimination traps (P1):**
- duckdb had TWO closure implementations (the hot vectorized bulk path and the per-edge slow fallback for intra-batch parent/child overlap) and memory had its own `_closure` dict — three places the closure could diverge. **P1-03' deletes all of them** and recomputes transitive reads on read (recursive CTE / shared BFS), making the divergence structurally impossible. **The regression net (P1-01) MUST include the intra-batch-dependency scenario (#10)** so the recompute reads are proven to reconstruct the same depth+path the old materialized slow path produced.
- **Recompute path order:** the case-4-style `[*ancestor_path, *descendant_path]` semantics must hold — both endpoints stay adjacent so `path_contains_edge` / reachability matches. The CTE/BFS must reconstruct path faithfully (no slicing/"tidying").
- **`atomic()` boundaries:** deleting the closure-maintenance INSERT/UPDATE statements from inside the duckdb `with atomic(self._con):` block must NOT orphan the remaining base-relationship retire-then-insert writes outside `atomic()`, and must NOT introduce a nested `atomic()` on the same connection. The recompute-read methods are pure SELECTs (no `atomic()` needed). This boundary is guarded duckdb-specifically by the existing `test_atomicity_contract.test_relationship_write_rolls_back_closure_on_cycle_in_batch` (NOT by a cross-backend scenario — memory is documented non-transactional, see the P1-01 finding).
- `path` element types differ across backends: memory paths hold FeatureId/UUID; duckdb (JSON-decoded) hold str. `path_contains_edge` / the reads use `==` (type-agnostic); the regression test normalizes by position-index, not raw UUID.
- The endpoint-validity sweep on the BASE relationship table stays per-adapter (storage-touching) and is divergence-sensitive — the orphaning-re-apply scenario (#8) must cover it.
- Memory's `_ZERO_RUN_ID` import sits at the BOTTOM of the file (deferred, to avoid an import cycle) — preserve that when removing the closure-render code around it.
- **Scenario reads ALREADY recompute on read** (`scenario_overlay.py:254-257`, `compute_scenario_closure`); no closure row is ever written with a non-null `scenario_id`. P1-03' makes the baseline branch do the structurally-equivalent thing, UNIFYING the two strategies. The doc claiming scenario-tagged closure rows + `is_removal` shadow rows (`06_CANONICAL_DATA_MODEL.md:466-467`) was never implemented — P1-04' corrects it.
- FK validation is ALREADY consolidated (`_fk.py` + `_shared.validate_feature_ids_exist` + memory `existing_ids`) — re-extracting it is churn with no win; #2's phrasing is stale on that half. Verify before touching.

**graphlib traps (P2-01):** `TopologicalSorter` breaks ties by INSERTION order and does NOT re-sort as later nodes unlock; today's Kahn does `ready.sort()` after EACH step. These are equal for the INITIAL ready set (build the predecessor map over `sorted(selected)` keys) but can DIVERGE for diamond/multi-level topologies. A single flat 3-independent-loader test will NOT catch this — the required test (P2-01 step 2) captures the current impl's output over chain + diamond + multi-level-wide topologies BEFORE the swap and asserts equivalence after. First confirm no consumer/test asserts exact order. Catch `graphlib.CycleError`, re-raise as `CycleDetectedError`; `exc.args[1]` holds the cycle node list — keep `sorted()` around it.

**httpx retry trap (P2-02):** `HTTPTransport(retries=N)` retries ONLY connection-establishment failures, not mid-body read timeouts or 5xx. When moving from `httpx.stream(...)` to Client+transport, MOVE `follow_redirects` and `timeout` (`_population_fetch.py:184-185`) onto the Client or WorldPop/GHSL 30x redirects break (they redirect to the actual file). There is NO existing `_build_client` helper — `_download_to_cache` (`:167`) does an inline `import httpx` + `httpx.stream(...)`.

**accessibility split traps (P4 #7):** `decorator.py:187` stamps `implementation_ref = f'{fn.__module__}:{fn.__qualname__}'` and the resolvability test getattr-walks it. The dynamically-built kernels set `_kernel.__module__ = __name__` and `globals()[slug] = _kernel` — the kernel factories + their globals()-binding MUST stay in `accessibility.py`. Moving them re-points every producer's implementation_ref and breaks the test + catalog projection. The pure CORE contains only helpers the kernels CALL, never the `@indicator` kernels. `_build_graph_cached` is in `_network_io` (untouched); keep `_routing_structures` (the only `load_network_graph_from_feature` caller) in `accessibility.py` so the core never imports `_network_io`. `_DENSITY_PER_SAMPLE_CACHE` is kernel-layer state — do not move it to the core.

**sample_point CRS guard (the #8 decline):** sample_point features store in the network's metric CRS, not 4326. The corruption to prevent is a hardcoded reproject-to-4326 that makes every sample_point tile 204 and the accessibility KDTree snap match nothing. With #8 demoted (no shared helper), the guard is a **one-line comment/assert at each `sample_point` FeatureWrite site** (`sample_point.py:320/387`) stating the geometry is already `shapely.wkb.dumps(point_in_network_crs).hex().upper()` with NO reprojection. For reference, POI passes `record.geometry_wkb_hex` (an already-upper-hex str populated upstream at OsmRecord construction, `poi.py:582`, from `str(point_hex).upper()`); open_space (`open_space.py:587`) and sample_point pass `shapely.wkb.dumps(geom).hex().upper()` at the FeatureWrite site.

**Readiness-gate traps (P5):** `make lint` is RED today (2 files need `ruff format`); `make type-check` is GREEN (0/191) — don't conflate. CI runs `mypy src/ghsci || true` with `continue-on-error: true` (`ci.yml:83-84`, advisory) while local is `mypy --strict` mandatory — a strict-only regression passes CI today (P5-02 closes this; the command/config is already identical, only the advisory escape hatches differ). `pyproject.toml:67` is `mypy>=1.20.0` (a FLOOR, not a pin) and CI installs bare `pip install ruff mypy` TWICE (UNPINNED, `ci.yml:45` AND `:73`, after the `.[test]` floor) — so a newer mypy can introduce new strict errors; **change the floor to a bounded pin in `[test]` and drop BOTH redundant bare installs BEFORE making the gate mandatory** (P5-02, required, not reactive). Labelling a PR `pre-merge` runs the Tier-4 INTEGRATION tier only; the closure-elimination author validated recompute-on-read at real (Las Palmas) scale LOCALLY, never in CI. The legacy↔modern indicator method is a per-slug parameter, not separate `__legacy` slugs (P5-06 documents it). GridLoader looks dead (registered, imported, never selected) but is parked-and-documented capability (P5-07 banners it; removal is a separate explicit-decision PR).

## 5. Over-Engineering Watchlist (consciously NOT doing)

- **NO shared `ClosureEngine` — the table is DELETED instead (B1).** The original plan extracted a storage-agnostic `ClosureEngine` to wrap the parallel memory/duckdb closure algorithm. That refactors AROUND the riskiest subsystem; the cleaner arch-aligned move is to DELETE the unused depth-2 materialized closure table and recompute transitive reads on read, unified with the existing scenario BFS. "Prefer deleting a problem over refactoring around it."
- **NO generic retire-then-insert / UpsertEngine** for feature+observation+indicator_result (P1-05 rejects it; this is the conscious decline of #2's code-extraction half). Their identity keys are three different domain contracts (feature: `(feature_type_id, source_id, source_record_ref)` + content-diff + orphan anti-join; observation: `(feature_id, attribute_key)`; indicator_result: result_set semantics). One indirection would couple unrelated rules and obscure them. The regression NET (P1-06), not a shared abstraction, is the right de-dup tool — the duplication is *test-guarded*, not extracted, by deliberate design.
- **NO extraction of the Arrow/bulk INSERT paths, the endpoint-validity sweep, or per-kind retire SQL** — storage-touching and legitimately differ (SQL semi-join vs dict-walk).
- **NO generic `Registry[K,V]` base (#5) — SKIP (conscious decline of a Medium review finding).** The base owns only ~15-25 LOC of trivial dict dunders; the load-bearing parts (loader `(provider,role)` key + `by_integration_role` index the DAG depends on; indicator slug key + `get_spec` + `to_manifest` + `manifest_hash`) all stay specialized. Trades obvious code for a generic abstraction over the two riskiest lookup tables; the cited drift risk is overstated. The user should know #5 is consciously declined, not delivered.
- **NO canonical-JSON library (RFC 8785 / orjson / json-canonical) for `_hashing` (P3-01).** These are internal content-hash keys that never leave the process; stdlib `json`+`hashlib` is the right altitude. A canonicalization lib would be a speculative new runtime dependency for sub-millisecond, non-interop-critical keys — violating the no-new-runtime-dep stance.
- **NO scope creep on httpx retry (#6):** `HTTPTransport(retries=)` only retries connection failures — resist tenacity, 5xx/read-timeout retries, or backoff policy.
- **NO second canonical form unless required:** Option A (one-time reset) is the DEFAULT; don't keep both `canonical_blob()` AND `legacy_blob()` unless Option B (P3-04) is genuinely needed for a specific key that must be preserved. Two canonical forms is itself a mild smell, and the cache/idempotency state is disposable and self-healing.
- **Keep the regression scenario list to ~11 cases**, each exercising a DISTINCT branch (incl. the mandatory intra-batch #10). Mid-batch rollback is guarded duckdb-specifically (existing atomicity test), NOT via a cross-backend scenario — memory is documented non-transactional. Resist redundant permutations that don't hit a new branch.
- **NO `_routing_structures`/`_prepare_routing` into the accessibility "core"** — they depend on `_network_io` (I/O) and FeatureRow/IndicatorResultRow shapes; they are kernel-prologue glue, not pure algorithm. Moving them drags `_network_io` into the "pure" core and defeats the testability goal.
- **NOT doing #8 (derived-loader FeatureWrite helper) — DEFAULT-SKIP.** 4 sites × ~7 LOC (poi.py:485, open_space.py:581, sample_point.py:314/381); `feature_id_for` is already shared. The prior plan itself rated #8 borderline-not-worth-it. The CRS-corruption guard (the real motivation) is delivered by a one-line comment/assert at each `sample_point` FeatureWrite site (NO reproject), not a new `_feature_writes.py` module. Promote to a real refactor (free-function `build_feature`, never a "derived loader base class") only if a 5th derived loader appears.
- **P5-04 (freshness helpers → service) is OPTIONAL** — forcing a service wrapper purely for symmetry is exactly the trap #9 warns against. The written rule (P5-03) alone satisfies #9 if the team doesn't want churn.
- **NO auth/observability/SaaS, NO new runtime dependency, NO new CI pipeline stages, NO coverage-gate tooling.** CI changes are limited to tightening an existing advisory gate (P5-02) — and pinning mypy is a *pin*, not a new dependency or stage. The Las Palmas legacy-validation stayed a manual local gate, never a CI stage. (Auth/observability/SaaS are out of scope per the user's stated posture and are deliberately NOT added regardless of any review pressure.)

## 6. Definition of Done / Deployment-Readiness Checklist

- [ ] **`make lint` exits 0** ("All checks passed!") — the only hard gate failure today (P5-01).
- [ ] **`make type-check` (`mypy --strict`) green** (0 issues / 191 files); CI runs the identical command (already `mypy src/ghsci`, strict via pyproject), non-advisory (`|| true` + `continue-on-error` removed), with **mypy changed from a `>=` FLOOR to a bounded pin in the `[test]` extra and BOTH redundant bare `pip install ruff mypy` lines removed** (P5-02).
- [ ] **Every new shared module passes `mypy --strict`** (`_relationship_validation.py`, `_hashing.py`, `_accessibility_core.py`, `_accessibility_config.py`) with fully-annotated generic containers — covered automatically by the strict gate since they live under `src/ghsci/`.
- [ ] **The loader-spec consistency check stays GREEN with zero loader-spec edits** for P2-01 (internal refactor that changes no loader role/upstream/param/produced-type).
- [ ] **The materialized closure table is DELETED** (`curated.feature_relationship_closure` + all closure-maintenance machinery in both adapters), and transitive reads RECOMPUTE ON READ (duckdb recursive CTE / shared memory BFS unified with the scenario path) — P1-03'.
- [x] **Closure-read regression net in place and GREEN** (P1-01 closure — DONE, 11 scenarios GREEN on the un-refactored materialized-closure code; incl. intra-batch #10) — must stay GREEN against the recompute reads after deletion. P1-06 (retire-then-insert) still pending. *The net surfaced one documented-by-design asymmetry (memory non-transactional), handled per the P1-01 finding, not "fixed."*
- [ ] **Recompute-on-read validated at real (Las Palmas) scale LOCALLY** before the P1-03' merge (the real `region→grid_cell→sample_point` hierarchy; it is the proof recompute-on-read matches the materialized closure it replaced). The P1-03' PR is labelled `pre-merge` so CI runs the Tier-4 integration tier. This validation was a manual local gate, never a CI step.
- [ ] **Closure-elimination docs reconciled** (P1-04'): `06_CANONICAL_DATA_MODEL.md` (closure section + false scenario-tagged-row/`is_removal` claim + performance-budget rows), `01_TERMINOLOGY.md`, `08_INDICATOR_AUTHORING.md` (multi-level `grouped_by` capability PRESERVED via recompute), `14_SCENARIO_ARCHITECTURE.md`, `20_MIGRATION_STRATEGY.md`, and the CLAUDE.md note.
- [ ] **P2-01 multi-level-DAG order-equivalence test captured against the CURRENT impl and passing after the graphlib swap**, with the "does any consumer depend on exact order?" question answered.
- [ ] **Full Tier 1+2+3 green** including `test_every_spec_implementation_ref_resolves_to_a_callable`, the legacy/modern indicator-method tests, and the loader-spec consistency check.
- [ ] **Persistent-key serialization decision RECORDED** in the P3-04 PR/CHANGELOG (Option A reset — the default — or Option B preserve for a named key) — never a silent invalidation. Exactly the 13 enumerated call sites touched.
- [ ] **Documented gotchas preserved and verified**: sample_point metric CRS (one-line guard at each FeatureWrite site), `_build_graph_cached` memo untouched, recompute-on-read path order (case-4 adjacency), accessibility implementation_ref stability, `atomic()` boundaries intact, etag 304→200 one-time miss noted in PR.
- [ ] **Boundary/parked-code rules written down**: API service-layer rule (P5-03), legacy/modern indicator-method note (P5-06), GridLoader parked-status banner (P5-07), the closure-elimination CLAUDE.md note (P1-04').
- [ ] **Findings consciously declined (not omitted)**: #5 Registry base (rejected), #2 retire-then-insert code extraction (replaced by a regression-net guard), the shared `ClosureEngine` (replaced by table deletion), #8 FeatureWrite helper (default-skip; CRS guard is a one-line assert), and a canonical-JSON library (stdlib instead) are recorded as deliberate deviations.
- [ ] **No new runtime dependency, no auth/observability/SaaS scope, no new CI stage** added.

## 7. Suggested Execution Order (top-to-bottom punch-list)

1. **P5-01** — `ruff format` the 2 test files; confirm `make lint` exits 0. *(Unblocks a clean CI run; zero coupling.)*
2. **P5-02** — ✅ DONE — pinned `mypy>=1.20,<1.21` in `[test]`, removed BOTH unpinned `pip install ruff mypy` lines, and made CI mypy MANDATORY (dropped `|| true` + `continue-on-error`). **Used the raw `mypy src/ghsci` command, NOT `make type-check`** — the Makefile prefixes `PY := .venv/bin/python` and CI installs into the runner's python (no `.venv`), same reason the lint step runs raw `ruff`. ⚠️ **Discovered pre-existing CI gap (out of scope, flagged):** the `fast`/`pre-merge` jobs run `make test-decorator/unit/contract/integration`, which all hit that same `.venv/bin/python` prefix — so CI's *test tiers* likely fail on the missing `.venv`. Fix needs an overridable `PY ?=` or a CI venv step; left untouched to not disturb the local `.venv` discipline. `make type-check` is the local gate (192→196 files clean).
3. **P1-01** — ✅ DONE — closure-read regression net built (11 scenarios incl. intra-batch #10), GREEN on un-refactored (materialized-closure) code; shared seams in `tests/_support/relationship_fixtures.py`, the existing relationship contract test refactored onto them (duplication removed). The one surfaced divergence (mid-batch rollback) was a documented-by-design memory asymmetry → handled by scoping it out of the cross-backend net (duckdb `atomic()` guarded by the existing atomicity test), not by changing the backend.
4. **P1-06** — ✅ DONE — extended the contract-tier regression net with an observation retire-then-insert net (per-`(feature_id, attribute_key)` retire-then-insert incl. re-upsert, second attr, NULL value, feature-type isolation; reads: `list_current_observations`/`list_current_values`/`list_for_feature`) and an indicator-result net (result-set lifecycle, `list_results`/`list_values_for_set`/`find_current_succeeded`/`find_active`/`get`, + duplicate-run guard, fixed timestamps for deterministic ordering). Both GREEN on current code (no latent divergence). *Note:* duckdb enforces the `indicator_slug → indicator_definition` FK that memory does not — the test registers the slug in both (a documented backend asymmetry, not a bug).
5. **P1-02** — ✅ DONE — extracted `validate_kind` + `reject_self_loop` to `_relationship_validation.py` (free functions, no class); deleted the byte-identical duplicates from both adapters; `path_contains_edge` deliberately NOT extracted (P1-03' deletes it). 9 unit tests + full contract tier GREEN; `atomic()` boundaries untouched.
6. **P1-03'** — ✅ DONE (code) — deleted the materialized closure table by **rewriting `0003`** (v1 migrations are pre-release, no deployed DBs → single-source-of-truth beats a create-then-drop migration) + all closure-maintenance machinery from both adapters; reimplemented `list_descendants_of`/`list_ancestors_of` as recompute-on-read (duckdb recursive CTE / shared `_closure_read.bfs_closure` in memory + scenarios); cycle prevention now walks base edges (`assert_acyclic_containment`); shared BFS extracted from `compute_scenario_closure`. P1-01 regression net GREEN against the recompute (duckdb CTE == memory BFS); full contract tier (599) + the closure-regression tests + schema-invariants/baseline (regenerated) GREEN; `atomic()` boundaries intact; lint + `mypy --strict` (193 files) clean. *6 pre-existing `test_grid_loader.py` failures are UNRELATED* (a region-count bug in this branch's in-progress region work — verified they fail identically with my changes reverted). Real (Las Palmas) scale validation of recompute-on-read still to run locally before any merge.
7. **P1-04'** — ✅ DONE — reconciled CLAUDE.md + the migration/interface/contract-test docstrings (P1-03') + the normative arch docs (`06` full rewrite of the closure section incl. an explicit "Superseded design (never implemented)" note retiring the B3 scenario-tagged-rows/`is_removal`-shadow design + the closure perf-budget rows; `01`, `02`, `03`, `05`, `08`, `10`, `11`, `14`, `19`, `20`, `README`, and the `sample_points` loader spec). Only the intentional 06 "superseded" note still names the old table. M10_* historical archives left as-is. Loader-spec consistency check green.
8. **P1-05** — ✅ DONE — #2 decision gate recorded (verified against code). **FK validation → KEEP (already consolidated):** `_fk.unknown_feature_ids_error` + `_shared.validate_feature_ids_exist` + memory `existing_ids`, used by all 3 repos in both backends. **Generic `UpsertEngine` → REJECT (explicit-decision):** three genuinely different write models — feature = full-set replacement keyed by `(feature_type_id, source_id, source_record_ref)` + orphan anti-join; observation = per-`(feature_id, attribute_key)` retire-then-insert; indicator_result = result-set *append* (no per-row retire at all → an UpsertEngine wouldn't even fit it). Retire-then-insert duplication is de-duplicated by the regression NET (P1-06), not by extraction.
9. **P2-01** — ✅ DONE — swapped `dag.py` to `graphlib.TopologicalSorter` (stdlib owns predecessor-counting + cycle detection via `prepare()`/`CycleError`). *Finding:* the resolver tests DO assert the exact OSM chain order incl. sibling tie-breaks, so used the incremental `get_ready()`/`done()` API with `min(ready)` to preserve the exact lexicographically-smallest order — behaviour-identical. Added diamond + multi-level guard tests (the discriminating case where naive `static_order()` would diverge). Resolver/orchestrator/dag order tests all GREEN.
10. **P2-02** — ✅ DONE — `_download_to_cache` now uses `httpx.Client(transport=httpx.HTTPTransport(retries=3), follow_redirects=True, timeout=…)` — connect-only retries (no tenacity, no 5xx/backoff); `follow_redirects`/`timeout` moved onto the Client. Added a `transport=` injection seam + MockTransport tests (happy-200, 404-allow_missing, redirect, retries-wired + split timeout). 37 tests GREEN.
11. **P3-01** — ✅ DONE — added `ghsci/_hashing.py` (`canonical_json`/`canonical_blob`/`canonical_digest`, all `sort_keys` + `separators=(",",":")` + `default=str`) + 5 golden-bytes/round-trip/idempotence tests. Stdlib only, no canonicalization library.
12. **P3-02** — ✅ DONE — migrated the **6 byte-identical** sites (nominatim, resolver source-fingerprint, region_service — deleting the duplicate local `_canonical_json`, pagination cursor, `_artifact_cache.fingerprint`, `_open_space_def.fingerprint_material`). Verified byte-identical via 62 behavioral tests; ruff removed the now-unused `import json`/`hashlib`.
13. **P3-03** — ✅ DONE — migrated etag (true ephemeral — one-time 304→200 miss) + `resolution.resolve_project_sources_json` (persisted-but-not-a-key; never hashed, read back as parsed JSON). No stored-snapshot fixture asserts its exact bytes.
14. **P3-04** — ✅ DONE — **Option A (deliberate one-time reset)** for the 5 persistent sites (manifest_hash, params_hash, input_fingerprint, idempotency_key, source_fingerprint): pre-release, no deployed state, self-healing. Grepped tests — the only hex literals are OSM md5s + a client idempotency-key header (not the changed hashes), so **nothing needed regenerating**. Full contract tier (601) + hash-affected suites GREEN; lint + `mypy --strict` (194) clean. *(2 integration failures — `test_real_chain_idempotency`, `test_indicator_worker_m10_4a` grouped_by — are PRE-EXISTING region/grid-setup breakage from this branch's in-progress region work; rigorously isolated: fail identically with my P1/P3 reverted, pass on clean HEAD.)*
15-18. **P4-01..04** — ✅ DONE — split `accessibility.py` **1162 → 775 LOC** (kernel layer) + new `_accessibility_core.py` (241 LOC — 10 pure Dijkstra/KDTree/interpolation/reproject functions + `_SPEndpoints`, zero I/O/config) + `_accessibility_config.py` (203 LOC — `_DestSpec`, `DESTINATION_CATEGORIES`, the 2 param models, `_DENSITY_PRODUCERS`, `_CURATED_CRS`). The `@indicator` kernel factories (`_make_distance_producer`/`_make_density_producer` with `__module__ = __name__` + `globals()[slug] = _kernel`), `_routing_structures`/`_prepare_routing` (the only `_network_io` callers), the density memo, and `accessibility_params_by_slug` **stayed** in `accessibility.py`. Config symbols re-exported from `accessibility` so resolver + test imports need no churn. **implementation_ref invariant preserved** (3 impl_ref tests GREEN). Added `test_accessibility_core_has_no_io_or_config_imports` (AST-based guard). 32 producer tests + 51 broader indicator/resolver/config + 24 catalog/decorator tests GREEN; lint + `mypy --strict` (196 files) clean.
19. **P5-03 + P5-05 + P5-06 + P5-07 + P5-08 + P5-09** — ✅ DONE — service-layer boundary rule (`api/__init__.py` docstring + new `17_API_DESIGN.md` "Route ↔ service ↔ repository layering" section); pagination retire-if note; legacy/modern indicator-method note in `indicators/builtins/__init__.py`; GridLoader parked-status banner (**already present** in `grid.py`); sample_point metric-CRS guard comment at the FeatureWrite site (the cut-#8 replacement); in-flight-guard inlined in `assets`/`indicators` routes. Lint + `mypy --strict` (196) clean; pagination/legacy/sample_point/409-guard tests GREEN.
20. **P5-04** — *(OPTIONAL — consciously SKIPPED)* relocating freshness helpers into `layers_service` is the symmetry-churn trap #9 warns against; the written rule (step 19) satisfies #9 without it.

**Minimum to be "green and shippable":** step 1 (P5-01). Everything else is regression-net + consistency/clarity hardening, sequenced so the riskiest storage change (deleting the materialized closure) never lands without its proven safety net underneath it — and never merges without the author having validated recompute-on-read at real (Las Palmas) scale locally, plus the `pre-merge` label so CI runs the Tier-4 integration tier.
