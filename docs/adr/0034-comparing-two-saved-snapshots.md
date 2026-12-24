# 34. Two saved snapshots are compared on the terms of the newer

- **Status:** Accepted — 2026-12-23
- **Deciders:** Rossano (owner)
- **Related:** ADR 0031 (a saved snapshot of a city is a folder), ADR 0033 (a saved
  snapshot is run again in a hidden project), `api/snapshot_change.py`,
  `api/snapshot_comparison.py`

## Context

Ten years apart, two published figures of a city differ for reasons that are not the
city's: the method and the software moved on, the population producer revised its past
years with its new release, the study area was redrawn. Subtracting one from the other
calls all of that change. In Las Palmas, GHS-POP 2025 less WorldPop 2030 is 44,140
people fewer; within WorldPop alone, 2025 to 2030, it is 196.

Official statistics recalculate the whole series when the method or the source changes,
and mark a break where they cannot (European Statistical System guidelines on revision
policy; the SDMX observation status *B*). No published method corrects a walkability
trend for the growth of OpenStreetMap.

## Decision

1. **The older data on the newer terms.** The older snapshot is run again, as a re-run is
   (ADR 0033), with the newer one's settings and today's software. The newer is run too
   only if other software made it, or if it is compared over a smaller area.
2. **The area both cover.** The data of a snapshot ends with its study area, so the two
   are compared over what they share, and the share is said. Areas are those of the
   newer snapshot. Snapshots that share nothing are refused.
3. **One release of the population data.** Two years of one release are compared as they
   are. Otherwise the older year is downloaded from the newer one's release: the only
   thing asked of a provider. If that release has no such year, or nobody can tell which
   release an upload is of, the series is broken. The nearest year does not stand in.
4. **Three figures.** *Published*, *revised* and *new*. Published to revised is the
   revision; revised to new is the *comparable change*, never "real change". A change
   smaller than its revision is marked.
5. **A break shows no change.** Every indicator that reads data which could not be put on
   the same terms gets none; the others do. This also covers greenness and heat layers
   finished by another method, and heat layers when the grid, the area or the population
   differs, since their scenes are not kept.
6. **What the figures rest on is said beside them:** the same population year on both
   sides, projections, the settings that differ, and that change includes what was newly
   mapped in OpenStreetMap.
7. **Nothing published is rewritten.** The outcome and the result files of the runs are
   kept in `comparisons/<older id>_<newer id>.json`, the latest one, until either
   snapshot is deleted.

## Consequences

- Figures are compared for the city and its named areas. Cells are not, as the two grids
  need not be the same one.
- If the software is updated between the two runs the comparison fails and says to
  start again.
- One comparison or re-run at a time per project. A comparison may be two runs, so two
  data preparations of one process overlap: QuackOSM, which uses DuckDB's one default
  connection, converts one at a time (`loaders/builtins/osm.py`).
