# 7. Two shipped editions from one repository: DuckDB individual, Postgres/PostGIS server

- **Status:** Accepted — 2026-08-28 (implemented: the Postgres/PostGIS
  adapter is contract-complete, selectable via `storage.backend`, and both
  editions carry their own performance certification)
- **Date:** 2026-08-24
- **Deciders:** Rossano (owner)
- **Note:** Superseded in part by [ADR 0026](0026-control-plane-owns-projects.md): projects, drafts and snapshots now live in the control plane, and the global `runs`/`tasks` ledger is gone.
- **Design reference:** [`docs/architecture/v2/README.md`](../architecture/v2/README.md)
  §5.9 (code topology), §7 (roadmap), §8 (rollout gates), §9 (risks)
- **Related:** ADR 0001 (contract tests over a real backend), ADR 0003 (names the
  PostgreSQL trigger), ADR 0004 (multi-user auth), ADR 0005 (single-worker API —
  this ADR resolves its "when to revisit")

## Context

ADR 0005 retained the single-worker API and recorded that every blocker is
DuckDB-specific: one process may open a DuckDB file read-write, `ProjectDbLease`
is an exclusive `flock`, and `_GLOBAL_LOCK` guards the spatial extension's
process-global GEOS/GDAL/PROJ state. It named PostgreSQL/PostGIS as the fallback
and DuckDB Quack as the first thing to re-evaluate.

The requirement has since changed shape. It is no longer *"migrate when DuckDB
runs out"* — it is **ship two products, permanently**: an individual edition that
must install no external database server, and a server edition for multi-user
hosted use.

That is not a decision about which engine wins. It is a decision to maintain two,
which is a different and larger commitment, and it needs recording before adapter
code exists.

The architecture already anticipated this. `03_STORAGE_ABSTRACTION.md` states the
app must not be DuckDB-bound; TID251 bans `import duckdb` outside
`storage/duckdb/**`; and `docs/architecture/v2/README.md` is a reviewed design for
the two-edition topology. **This ADR does not restate that design.** It records the
decision to adopt it and the invariants that bind every PR under it.

## Decision

**Adopt the two-edition topology of v2 §5.9.** One repository, one `main`. The
individual edition keeps embedded DuckDB; the server edition adds a
Postgres/PostGIS backend behind the same ports.

**No second repository, no long-lived branch, no fork.** The shared surface —
domain, indicators, loaders, API, SPA — is the majority of the codebase; isolating
the engine-specific minority by duplicating the majority is the wrong trade. Work
proceeds as ordinary short-lived PR branches off `main`. The Postgres adapter is
unreachable in production until the final PR relaxes the guard in
`StorageManager.open_global_backend`, so incomplete adapter code on `main` is inert
by construction rather than by discipline.

Five invariants, binding on every future PR:

1. **Results are identical across editions.** Same project, same config, same
   inputs, same indicator values. Numeric parity is a **release gate**, not a smoke
   test (v2 §5.13, §9). GHSCI exists so cities can be compared; two editions
   producing different numbers for the same city would invalidate the tool, and
   would not be noticed for months.

2. **Editions may differ in _how_, never in _what_.** Connection model, locking,
   worker topology and query strategy are free to diverge behind the ports.
   DuckDB-specific machinery — `_GLOBAL_LOCK`, file leases, app-level FK checks,
   closure recompute-on-read — stays with the DuckDB adapter; Postgres uses MVCC
   and real foreign keys instead. What must not diverge is any indicator
   definition, output, or unit.

3. **Rasters stay file- and object-store-based in both editions. PostGIS raster is
   not adopted.** Rasters are already handled outside the database — `rasterio` +
   `exactextract` zonal statistics in the raster loaders — and the
   cloud design keeps them as artifacts in object storage. In-database rasters
   would bloat the database, complicate backup, lose to `exactextract` on the one
   operation performed, and — decisively — create a capability the individual
   edition could never follow.

4. **The ports are not frozen. When a port shape forces the server edition to be
   slow, change the port — for both adapters.** The 24 Protocols were designed
   against DuckDB and some encode its shape in their signatures, not merely in
   their implementations. `list_values_for_set` returns
   `dict[FeatureId, float | None]`, which *forces* materialising every row into a
   Python dict; `_reporting_order_memoized` sorts UUIDs and hashes them in Python,
   which on Postgres is one query. An adapter cannot be fast inside a signature
   that mandates slowness.

   The reflex under deadline is to work around the signature inside the adapter and
   ship it, at which point the ceiling is permanent and invisible. The correct move
   is to widen the port and let DuckDB implement the new shape too, even if less
   efficiently there — it is the smaller deployment, and the contract suite proves
   the change kept both correct.

   **Corollary — the anti-mirroring list.** These exist because DuckDB lacks
   something Postgres has. Porting them would be crippling in the literal sense,
   and none may appear in a Postgres adapter:

   | DuckDB workaround | Postgres must use |
   | --- | --- |
   | `storage/_fk.py` — app-level foreign-key checks | real `FOREIGN KEY` constraints |
   | `storage/_closure_read.py` — closure recompute-on-read | recursive CTEs / a maintained closure |
   | Python-side canonical ordering + digest | `ORDER BY` and hashing in SQL |
   | full-dict materialisation of a result set | a server-side cursor or SQL-side join |
   | `bulk_insert_arrow` | binary `COPY` |
   | `_GLOBAL_LOCK`, file leases, lock-avoidance caches | MVCC |

5. **Each edition carries its own performance certification.** Invariant 1 proves
   the editions compute the same numbers and says nothing about what they cost —
   on its own it would let the server edition run an order of magnitude slower than
   it should and call that a pass. Crippling by mirroring is therefore invisible to
   every correctness gate in this repository, and a rule that cannot fail a gate is
   a preference, not an invariant.

   `make test-perf-certify` already asserts class speedups against a committed
   baseline. The server edition gets its own baseline and its own certification run
   in the edition matrix; a change that makes it behave like the DuckDB edition
   fails there, loudly, in the PR that causes it rather than a year later.

**Feature divergence is allowed only by explicit listing.** Some capabilities are
inherently server-only (multi-tenancy, per-tier quotas, org-level sharing). That
list must be written down and kept short. Every addition to it is a decision, not a
side effect. When the list stops being short, the one-repository answer is no
longer obviously right and this ADR should be revisited.

## Alternatives considered

**DuckDB Quack** — client-server DuckDB over HTTP. ADR 0005 named it as the
preferred route to concurrency; status verified 2026-08-24:

- released as a **preview extension on 2026-05-12**, and **graduates to stable in
  DuckDB v2.0** ([Quack: The DuckDB Client-Server
  Protocol](https://duckdb.org/2026/05/12/quack-remote-protocol));
- v2.0 is *"coming this fall"* with **no release-candidate or final date** as of
  DuckDB's own 2026-08-17 preview post; preview builds exist ([A Preview of DuckDB
  v2.0](https://duckdb.org/2026/08/17/duckdb-20-highlights));
- queries execute **on the remote server** and results stream back to the client;
- multiple processes may write the same table without locking each other out,
  measured at ~5,434 tps across 8 parallel threads, above which DuckDB's own limit
  on concurrent insertions into one table becomes the ceiling — comfortably beyond
  ADR 0005's envelope of 2–3 simultaneous applies.

Of the three blockers ADR 0005 records, Quack would address two (one process
read-write; `ProjectDbLease`'s exclusive `flock` turning cross-worker reads into
409s). It does **not** address the third: `reconcile_orphaned()`'s blanket
`UPDATE … SET status='failed' WHERE status='running'` carries no process, host or
age predicate, and would destroy sibling workers' state under any protocol. That
one is ours.

**`_GLOBAL_LOCK` remains the deciding unknown.** It is not a database lock — per
ADR 0005 it guards the spatial extension's process-global GEOS/GDAL/PROJ state. If
server-side execution means the API process no longer loads the extension, the lock
becomes unnecessary; neither source states whether a Quack client must load spatial
locally, so this is unverified and is the question to answer before adopting it.

Quack nonetheless does not satisfy *this* decision — but the reason has to be
stated carefully, because ADR 0008 narrowed the near-term target to a single
managed server and in doing so removed the obvious one.

For the **destination** — a hosted, multi-tenant service — Quack is a concurrency
answer to a product question: that edition needs tenant isolation, pooling and
managed backup/DR, none of which follow from multi-process access to one database.

For the **managed server alone**, that argument does not hold. What is wanted
there is exactly what Quack claims to provide, and ADR 0008 says as much: not
multi-tenancy, but the removal of the single-writer ceiling. So the decision to
adopt Postgres for the managed server rests on it being the same engine the hosted
edition will need — one adapter, built once, rather than a DuckDB-Quack step that
would be replaced. That is a real reason and a weaker one than "Quack cannot do
it", and it should not be quoted as the latter.

If the hosted edition is ever abandoned, this alternative deserves to be reopened
rather than treated as settled.

Where it stays live is the **individual** edition — and that evaluation carries a
cost this ADR should name. v2.0 ships **storage format version 2.0.0** plus
breaking changes. `pyproject.toml` pins `duckdb==1.5.5` exactly because 1.5.3
*"fatally invalidated the project DB mid-apply"* (Las Palmas: 54/54 on 1.5.2,
failing at sample_points on 1.5.3), and the pin's safety argument rests on
`storage_compatibility_version` defaulting to v0.10.2 with GHSCI never raising it.
A new **default** storage format is precisely that hazard class. Per the rule
already written beside the pin, re-pinning is a measured act: run
`python -m ghsci.tools.duckdb_geometry_probe` and read its gate cell first.

**Two repositories, or a long-lived branch.** Rejected. Both require hand-carrying
every domain change between copies forever, and a new indicator must land in both
editions in one PR.

**Capability flags** (`backend.supports_concurrent_readers`, branched at call
sites). Rejected as a strategy. It doubles the paths the contract suite must assert
and scatters edition-awareness through application code. Coordination differences
belong behind one injected seam chosen at startup, not behind flags tested in
twelve files.

## Consequences

- **Dual maintenance is permanent**, not transitional: two support matrices, two
  upgrade paths, two backup stories (copy a file vs `pg_dump`).
- **CI must run both matrices** or the individual edition becomes the untested one.
  The contract tier is parametrised by backend as of PR #179 and prints the backend
  in every test id, so coverage is visible rather than assumed; a backend whose
  service is absent skips with a named reason rather than vanishing.
- **The API contract becomes edition-dependent.** `PipelineRunningError` — refusing
  a read while a run holds the project — is honest on the individual edition and
  must not exist on the server edition. It is public wire behaviour that the SPA
  codes against, and the same SvelteKit build serves both. This is the one place
  the split reaches the client, and it needs designing rather than discovering.
- **ADR 0005's operating envelope** (5–20 users, 2–3 simultaneous applies, a project
  unreadable for ~15 minutes mid-apply) describes the **individual** edition from
  here on. It is not a statement about the server edition.
- **The perf gate is a P0/P1 deliverable, not a nicety.** Until the server edition
  has a certification baseline, invariant 5 is unenforceable and invariant 4 has no
  detector — the two together are what keep the ports honest, and neither works
  alone.
- This is a multi-month programme (v2 §7), not a configuration change.

## Revisit conditions

- The explicit server-only feature list stops being short.
- A port change demanded by invariant 4 would make the DuckDB edition
  unacceptably slow. That is the first real evidence that one set of ports cannot
  serve both, and it invalidates the premise of this ADR rather than being a
  detail to absorb.
- Numeric parity cannot be met, or can only be met by constraining the server
  edition to the individual edition's behaviour — at which point the server edition
  is not worth its operational cost.
- **DuckDB v2.0 GA**, for the individual edition only (see Alternatives). Targeted
  for autumn 2026 with no date announced as of 2026-08-24; the trigger to re-read
  this is the release announcement, and the first question is whether a Quack
  client must load the spatial extension locally.

## Sources

Consulted 2026-08-24 for the Quack and DuckDB v2.0 claims above:

- [Quack: The DuckDB Client-Server Protocol](https://duckdb.org/2026/05/12/quack-remote-protocol) — DuckDB, 2026-05-12
- [A Preview of DuckDB v2.0](https://duckdb.org/2026/08/17/duckdb-20-highlights) — DuckDB, 2026-08-17
- [DuckDB Quack: Client/Server Protocol over HTTP for Multi-User Analytics](https://www.infoq.com/news/2026/05/duckdb-quack-protocol/) — InfoQ
- [DuckDB 2.0 coming this fall with client/server mode](https://www.infoworld.com/article/4210635/duckdb-2-0-coming-this-fall-with-client-server-mode.html) — InfoWorld
