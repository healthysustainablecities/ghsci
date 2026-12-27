# Immutable indicator publication for maps

**Closed.** The proposed revision store and migration were rejected. Map continuity is implemented in `3772b6e21` and its ancestors. This is a decision record. The [pipeline roadmap](../../../reports/ARCHITECTURE_REVIEW_PIPELINE_2026-12-24.md) tracks the remaining work.

## Why the proposal ended

The first prototype skipped publication work. A repeat with equivalent workloads missed the proposed 5% overhead budget on PostgreSQL. The smaller DuckDB file-link experiment slowed publication in 11 of 12 pairs, with a median increase of 57 ms. It also left a separate path for cached raster tiles. Neither design justified managing another set of published files.

Keep [the two editions](../../adr/0007-two-editions-duckdb-and-postgis.md), the existing publishers and the SQLite workflow ledger. No new catalog, publication pointer, hard links, migrations, data backfill or v1 compatibility layer. The earlier twelve-task rollout and cutover runbook are retired. There is no dependent migration for preparation, reports, exports or saved cities.

## Implemented behavior

- PostgreSQL can serve the previous publication during indicator computation. Analysis pairs the mapped result and regional value from one workspace response. A fresh tab can read them.
- DuckDB gives the worker exclusive access. The [workspace endpoint](../../../src/ghsci/api/routes/workspace.py) reports when an indicator worker blocks reads. The [results controller](../../../svelte/src/lib/analysis/resultsController.svelte.ts) can hold the credited frame already on screen for the same project and preparation. A fresh tab waits, then recovers automatically.
- Both editions label previous results and stage the replacement. Preparation changes, withdrawal or loss of the required attribution stop the hold. A denied workspace request closes the project and removes its cached reads. Revocation is observed on the next request.
- This covers the Analysis grid. An uncached old tile can disappear during a pan after pruning. Cross-consumer consistency and an offline or cold-start guarantee are outside this decision.

## Verification and rollback

[Paired browser checks](../../../reports/map-continuity/results) covered a changed walkability formula, cancellation, worker failure, denial and sign-out. Both editions kept the original 110 sampled pixels, legend and hover at the locked sample during the formula change. The open and fresh tabs ultimately showed 0.82 instead of 1.16. An earlier fixed-time sample still showed the labeled previous result. Wait for the switch with a deadline when repeating this check.

[Authenticated transfer checks](../../../reports/map-continuity/ownership.txt) confirmed that the former owner received 404 for the workspace and a warm PNG and the new owner received 200. Retest both the visible project and the server responses when modifying this code.

Release the matching API and frontend together. No data conversion is required. For a regression limited to desktop continuity, disable the hold by reverting the lock signal and frame fallback together while preserving the project access guard. Verify withdrawal and ownership transfer again. Reopen this proposal only for a demonstrated requirement such as fresh desktop access during long locks or reproducible disagreement between consumers. Quantify the impact and compare the smallest fix on equal workloads first.
