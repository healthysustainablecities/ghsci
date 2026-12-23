# 31. A saved snapshot of a city is a folder that describes itself

- **Status:** Accepted — 2026-12-22
- **Deciders:** Rossano (owner)
- **Related:** ADR 0024 (source pins), ADR 0028 (grid values as files), ADR 0030
  (published runs record their inputs), `api/city_snapshots.py`

## Context

The record of ADR 0030 says which data made the results on show. It keeps neither: the
next run replaces the results, an update moves the pins, and the files go with them.
To compare a city with itself in ten years, or to run it again on the data of today,
the results and the input files must still be there.

## Decision

1. **The owner saves one.** Keeping every run would fill the disk with runs nobody
   wants. Every run still has its record.
2. **A folder, no tables.** `artifacts/city_snapshots/<project>/` holds every kept file
   once, under its SHA-256 (`sha256/<hash>`), and one JSON file per snapshot that names
   them. That file is the snapshot, and is written last. It works the same in both
   editions, and a folder restored from a backup can be read without a database, by
   a person too.
3. **Beside the project's files, not among them.** Whatever tidies those (a run, Reset
   project data, Clear downloads) does not come here. Deleting the project does.
4. **What is kept.** The result files, the PDFs made from them, the settings, both
   records, and the inputs: the OpenStreetMap city extract (the download, when the
   extract cut from it is gone), the population and timetable files, and the finished
   satellite and heat layers. Satellite scenes and worldwide files are not kept: the
   record has their ids. A layer built from OpenStreetMap, and the file a study area or
   areas came from, are kept when they are there; what is absent is listed in
   `not_kept`.
5. **All or nothing.** When a needed file is gone, nothing is saved, and the answer
   names it. A gap found in ten years cannot be filled.
6. **By hash, not by path.** Files move, and a run removes its copy of an upload. A file
   is looked for in the record's own paths, the download cache and the files the
   settings name, and is kept only if its bytes have the recorded hash. Every kept file
   is hashed again once it is in the folder.
7. **Hard links where the disk allows.** A new snapshot then takes almost no space until
   the project's own copy goes.
8. **Only results of the current data.** Results older than the data preparation on show
   are refused, since their files may already be going.

## Consequences

- Measured on local cities, all files counted: Zaandam 24 MB, Las Palmas 37 MB, Milan
  130 MB, Amsterdam 168 MB, New York 461 MB. Saving takes 1 to 4 s.
- A snapshot is as durable as its backup: the grid file copy takes the folder too
  (`docs/DEPLOY.md`), and the restore drill checks it.
- The files hold local paths, inside the records. The API gives only what it picks from
  them: a snapshot's name, dates and size, its files by their path in the snapshot, and
  its inputs with the time each describes, its release and the day it was retrieved
  (`catalog/vintages.py`). Whatever shows or exports more must leave the paths out.
- A snapshot can be computed again from its files (ADR 0033).
- `CITY_SNAPSHOT_VERSION` names the shape. Fields may be added; a changed meaning raises
  it, and old snapshots must stay readable.
