# 11. A feature has two identities: a versioned row id and a logical key

- **Status:** Accepted — 2026-10-01
- **Date:** 2026-10-01
- **Deciders:** Rossano (owner)
- **Related:** `06_CANONICAL_DATA_MODEL.md` (temporal versioning, ingestion
  idempotency), `src/ghsci/loaders/builtins/_grid_registry.py` (`grid_id`,
  `cell_key`), Postgres migration 0016

## Context

After the London re-runs of 2026-10-01 the question came up whether grid cells
should be keyed by a stable cell id instead of a generated UUID. The proposal
was to fix two things: re-runs re-issuing every cell, and the cost of re-linking
1.6 million sample points to the re-issued cells.

That rested on a conflation. A feature row's UUID names one temporal version of
the feature. When its content changes, the old row is retired (`is_current =
false`, `valid_to` set) and a new id is issued. History, provenance, scenarios
and foreign keys therefore keep pointing at the version they meant. A grid
cell's logical identity is a different thing: `cell_key =
"<grid_id>:<row>:<col>"`, where `grid_id` digests the lattice's CRS, cell size
and origin. It is stable across versions, runs and vintages, and it already
exists.

The re-issue churn was never caused by the UUIDs. The loader finds the prior row
through its stable `source_record_ref`; it issued a new id because the bytes
differed. Re-runs now reuse unchanged loader output and write only rows that
differ, which removes the churn without touching identities.

## Decision

1. **Row ids stay versioned UUIDs.** They remain the targets of foreign keys,
   lineage and scenario references, and every relationship keeps pointing at a
   row id. Relationships are not re-keyed by logical key.
2. **`cell_key` is the logical key** for a grid cell. Use it to join the same
   cell across runs, vintages and projects, never the row id.
3. **At most one current grid cell per `cell_key` in a project.**
   - Postgres: a unique partial index (migration 0016).
   - DuckDB: a check inside the apply's transaction, because the embedded
     schema allows no unique indexes.
   - The current-identity index already made a key unique within one source.
     This also refuses a second source's current copy of the same lattice,
     which would count the same people twice in every aggregate.

## Consequences

- A loader that legitimately replaces one grid with another (for example, a
  different aggregation lattice) must retire the old cells in the same apply
  before the new ones become current, as the existing orphan retirement does
  within a source. Two current lattices for one project are now a refused write
  rather than silent double counting.
- `raster_pixels` grids carry no `cell_key` and are not constrained by it.
- Re-keying relationships to a logical entity would be a separate, much larger
  temporal-model decision. It is not taken here.
