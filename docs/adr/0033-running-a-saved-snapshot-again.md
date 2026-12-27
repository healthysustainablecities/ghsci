# 33. A saved snapshot is run again in a hidden project

- **Status:** Accepted — 2026-12-23
- **Deciders:** Rossano (owner)
- **Related:** ADR 0030 (published runs record their inputs), ADR 0031 (a saved snapshot
  of a city is a folder), `api/snapshot_rerun.py`, `api/snapshot_compare.py`,
  `loaders/builtins/kept_layers.py`

## Context

A snapshot keeps the results and the files behind them. That proves what was used, not
that the figures can be made from it, and it does not say what a newer version of the
software would answer. Both need the snapshot computed again, years later, when the
providers may have moved or replaced their files.

## Decision

1. **A project of its own, that no list shows.** The snapshot's settings become an
   ordinary project marked with the project and snapshot it is of
   (`projects.rerun_of_*`). Everything that queues, runs, recovers and deletes projects
   does so for it, in both editions, and the live project is never opened for writing.
   Once its results are stored it is deleted.
2. **Only the kept files.** Each source is pointed at its file: the map extract, the
   population raster, the timetables, the study area and the custom areas. The
   greenness and heat layers are read as they were finished, since scenes are not kept.
   Every file is hashed first, and a damaged one refuses the re-run. No provider is
   asked for anything.
3. **Today's software.** The point is to compare. Repeating the code of the day as well
   means checking out the recorded version.
4. **A verdict per indicator.** *Identical*; *within tolerance*, when no value moved by
   more than one part in a million (or 1e-6 below 1), the legacy parity gate's limit;
   *different*; or *missing*, when it is no longer computed. A value where there was none
   is different. A missing row differs from an explicit null. When a saved result
   includes a quality flag, that flag must agree exactly, even for equal numbers.
   Count a row once if both its value and flag changed. The maximum difference
   measures numbers only. Saved files without flags and wide sample-point columns
   support numeric and presence checks only. The verdict lists changed code and
   library versions alongside the figures.
5. **Matched by place.** Feature ids are drawn anew in each project, so values are
   matched by the bounds of their cell, point or area.
6. **The latest is kept** in `reruns/<snapshot id>.json`, its result files among the
   snapshot's. The snapshot itself is never changed.
7. **One at a time per project.** It costs as much as an analysis.

## Consequences

- A background step stores the results and asks for the deletion. It finds its work in
  the database, so a restart loses nothing; a re-run whose snapshot or project was
  deleted is stopped and removed.
- A snapshot whose settings this version can no longer read is refused, with the reason.
  Its results stay readable.
- A change to what a satellite loader stores must keep `kept_layers.py` able to read the
  layers of older snapshots.
