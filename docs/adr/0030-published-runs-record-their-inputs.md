# 30. A published run records what it was made from

- **Status:** Accepted — 2026-12-22
- **Deciders:** Rossano (owner)
- **Related:** ADR 0003 (phase publication), ADR 0024 (source pins), ADR 0028
  (grid values as files), `workflow/provenance.py`

## Context

A year later the question is which data made these indicators. Everything that could
answer it described the present:

- a pin (ADR 0024) is one row per source, and an update overwrites it;
- a reused ingestion run is handed to the newest phase that used it, so an older
  phase loses its list of inputs;
- publishing results prunes the ones before them, with their lineage.

## Decision

1. **Copied once, at publication.** When data preparation or indicators are published,
   what they were made from is written into the output's
   `phase_outputs.artifact_manifest_json`, under `provenance`. That row is already
   written with the marker, finished after a crash, the same in both editions, and
   never rewritten or pruned. A table of its own would need all of that again.
2. **Two records, linked.** Data preparation records its inputs. Indicators record
   their result sets, and name the data preparation by output id and by the SHA-256 of
   its record. `report_run.sources_json` names the indicators the same way. A changed
   record is therefore visible from the report. The data preparation named is the one
   the results were computed from: the one current when the run started, and for results
   kept because a later run failed in part, the one of the run that made them.
3. **What an input holds.** The pins as the run left them (address, release, scene ids,
   content hash), the download and the file prepared from it (for OpenStreetMap, the
   day the extract describes), the files read, the loader's parameters and details (for
   population, the year asked for and the year used), and the code, settings and tool
   versions it was made with. A reused input keeps the versions of the run that made it,
   taken from the record before; they are empty when that one has none.
   A layer that stays from an earlier run because its optional loader failed is listed
   too, as `carried_over`: indicators still read it. Its sources come from the earlier
   record, or are empty, because the pins may have moved since.
4. **The study area by its shape.** Its hash is always recorded. Where it was found by
   place name the shape is kept too: the geocoder may draw it differently next time,
   and nothing else holds it.
5. **Long text is recorded as a hash.** The study area is a parameter of four loaders
   and was 450 KB of a 505 KB record. Status polls read this column.
6. **The record holds its files.** The download store's size budget spares files named
   by the record of the current data preparation, or of the one the current indicators
   came from (`cache_retained_artifacts`), as it spares pinned ones.
7. **Publication does not depend on it.** A passing database problem is tried again, and
   a locked project is waited for. If a record still cannot be built the output is
   published without one and the failure is logged: hours of computing are not lost to
   their description. A reader must treat a missing record as unknown.

## Consequences

- The record identifies inputs. It does not archive them: "Clear downloads" still
  removes the files, and older runs hold none. Keeping a run whole is what a saved
  snapshot is for.
- Outputs published before this have no record, and cannot be given one: their pins may
  have moved since.
- Records hold local file paths. They are not served by the API; whatever shows or
  exports one must leave the paths out.
- `PROVENANCE_VERSION` names the shape. Fields may be added; a changed meaning raises it.
