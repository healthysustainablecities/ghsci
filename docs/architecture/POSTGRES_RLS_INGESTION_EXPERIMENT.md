# PostgreSQL ingestion with row-level security

Date: 2026-09-15. Status: local experiments only; no deployed changes.

## Method

The actual migrated PostgreSQL schema, including indexes, foreign keys and RLS,
was used in isolated test schemas. Each comparison created fresh schemas with
two differently owned projects, avoiding growth in partition count across trials.
Every timed checkout executed as `ghsci_app` with a principal bound and asserted
`row_security_active('feature') = true`. No RLS policy or constraint was disabled.

The synthetic fixture has 10,000 point features, 10,000 numeric observations and
10,000 containment relationships, plus the parent region. Attribute text includes
Unicode, tabs, backslashes and newlines. This is not a London-scale benchmark and
does not yet cover polygon complexity, nonempty lineage or all identity cases.

Five trials alternate baseline/candidate order. Times include the complete apply,
validation, inserts, requested statistics refreshes and commit. Fixture generation,
schema creation and output comparisons are excluded. Memory was not measured.

The experimental candidate COPYs variable columns into private temporary tables,
then uses the original INSERT projections into RLS-protected tables. A reference
stage is reused for duplicate checking, identity lookup and orphan selection.
Existing array construction and other validation remain; this is not the final
bounded-memory integration. The monkeypatch/SQL matching is benchmark-only code.

## Results: existing runtime privileges

Median seconds, five paired trials:

| Apply state | Current writer | COPY stages + reference reuse | Reduction |
|---|---:|---:|---:|
| Fresh | 5.0285 | 4.8734 | 3.1% |
| Same inputs | 4.8455 | 4.7272 | 2.4% |
| One changed feature | 4.8420 | 4.7576 | 1.7% |

Same inputs are not an entirely no-op apply: existing semantics retire and
replace observations and relationships. These semantics were not changed.
The candidate alone fails the 20% persistence-improvement gate.

A separate statement trace attributed approximately 2.15 seconds to observation
INSERT and 2.26 seconds to relationship INSERT in the baseline fresh apply.
The corresponding staged INSERTs were approximately 2.17 and 2.25 seconds.
Transport was therefore not the dominant cost in this configuration.

## Statistics-maintenance finding

The writer already calls `analyze_project_partition` before dependent inserts,
specifically to avoid expensive foreign-key plans against initially empty
partitions. The restricted role cannot perform that refresh with current grants.
A direct check on a disposable schema returned:

```text
role, RLS active, MAINTAIN: ('ghsci_app', True, False)
permission denied to analyze "feature", skipping it
permission denied to analyze "feature_unassigned", skipping it
```

PostgreSQL emits a warning rather than failing the apply. A successful ANALYZE
call at the Python level is therefore not proof that statistics were refreshed.

Granting MAINTAIN on the disposable curated tables only, without disabling RLS,
gave these fresh-apply medians across five further alternating trials:

| Writer | Seconds |
|---|---:|
| Current writer, statistics refresh permitted | 1.3352 |
| COPY stages, statistics refresh permitted | 1.0888 |

Compared with the original restricted-role baseline, the statistics-enabled
baseline is 73.4% faster and the combined candidate is 78.3% faster (4.62x).
COPY adds an 18.5% reduction over the statistics-enabled baseline, below the
20% gate. The permission variants ran in separate groups, not interleaved;
repeatability at metropolitan scale remains unproven.

## Correctness and security scope

All measured runs compared the stored reference, geometry/SRID, attributes,
numeric observation, quality flag and relationship kind, with equal results and
10,000 joined rows. Generated history IDs/timestamps were not compared across
independent projects; this is not a substitute for the full contract suite.

After every apply, the restricted role was unable to read the other project.
A COPY-fed staging row targeting that other project was rejected at final INSERT
with a row-level-security error. The rejection used a savepoint; the valid apply
was not rolled back. Full failure-injection and concurrency tests remain future
integration gates.

## Decision and next work

1. Prioritize a narrowly authorized statistics-maintenance mechanism. The broad
   MAINTAIN grant was an experimental control on disposable tables, not a
   production recommendation. Keep tenant visibility and write policies intact;
   account for maintenance's locking/availability privileges in the design.
2. Make skipped statistics refreshes observable; test using the restricted role,
   not only the schema owner. Verify the deployed role before attributing London's
   timings to this local finding.
3. Reassess COPY after the statistics issue is fixed. Reuse stages for additional
   validation and remove redundant array construction only with measured benefit.
4. Adjacent measured/code-review candidates: repeated full-batch endpoint binds;
   observation return-object materialization despite `materialize_applied_rows=False`;
   indicator-result array insertion; conversion of columnar compute intermediates
   into UUID-keyed Python dictionaries. Benchmark these separately; no speed or
   memory improvement has yet been established for them.

No production grants, role changes, application writer changes or deployment
were performed for these experiments.

## Reproduction

Use an explicitly disposable local PostgreSQL database. The harness creates and
drops its own uniquely named test schemas, never the canonical fixture schemas:

```sh
export GHSCI_TEST_POSTGRES_DSN=postgresql:///your_disposable_test_database
.venv/bin/python -m tests.perf.postgres_apply_smoke --candidate tests/perf/_copy_stage_candidate.py --rls
.venv/bin/python -m tests.perf.postgres_apply_smoke --candidate tests/perf/_copy_stage_candidate.py --rls --maintain --fresh-only
```

Use `--repeats 1 --fresh-only --trace` for a short SQL diagnostic.
COPY timings are included in wall/phase times, not in the execute-only SQL trace.

References: [PostgreSQL COPY and RLS](https://www.postgresql.org/docs/17/sql-copy.html),
[bulk loading and statistics](https://www.postgresql.org/docs/17/populate.html).

## Implemented scoped refresh (2026-09-16)

Migration 0014 adds a non-public `refresh_project_statistics(uuid, text)` function.
The application receives EXECUTE on that function, not MAINTAIN or ownership.
It checks the bound principal against the project's ownership policy, holds a
share lock on the project while refreshing, accepts only the five fact-table
names, and resolves only that project's attached partition in the fixed curated
schema. A missing partition is an error, never a fallback to a shared parent.
Its SECURITY DEFINER body has a fixed `pg_catalog, pg_temp` search path and fully
qualified application-table references. The function owner must own (or inherit
ownership of) the target partition; otherwise it fails instead of accepting a
skipped ANALYZE. Public EXECUTE is revoked in the same migration transaction.

The shared `analyze_project_partition` entry point routes RLS-constrained callers
through this function; privileged callers retain the direct path. Post-apply
refreshes are now project-scoped too. Deployment-wide parent statistics remain
an administrator maintenance responsibility, not a tenant capability.

A paired before/after test on the same fixture, with five alternating trials,
compared the implemented path against a benchmark-only reproduction of the old
statistics calls. No MAINTAIN grants or COPY changes were used:

| Fresh apply with RLS | Median seconds |
|---|---:|
| Pre-fix statistics calls | 4.9906 |
| Scoped refresh implementation | 1.3633 |

This is 72.7% less time (3.66x throughput for this fixed batch). Compared stored
values matched; cross-tenant staged writes remained blocked. This does not
establish a London-wide saving or lower peak memory.

The initial regression run passed 57 PostgreSQL tests covering columnar apply,
partition statistics, migration bootstrap and RLS. New adversarial checks cover
other owners, blank/missing identities, unknown projects, arbitrary target names,
temporary-table shadowing, missing partitions, fixed definer search path and
non-public EXECUTE. A restricted-role contract proves feature and observation
statistics are present before the apply transaction commits, including lineage
insertion. COPY remains experimental because its incremental gain did not pass
the adoption gate.

After integration with main, 61 targeted tests passed, including the newer
indicator-result statistics contract exercised as both owner and restricted
runtime role. Ruff and targeted source type checking passed. The implementation
therefore also covers indicator-result publication through the same shared
statistics helper; it does not introduce a second maintenance mechanism.
