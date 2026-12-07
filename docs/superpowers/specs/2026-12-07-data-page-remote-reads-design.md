# Data page: the satellite datasets a project read

Short design for stage 3 of `2026-12-03-sources-and-indices-design.md`. Approved by the
owner on 2026-12-07. It replaces that design's "Layers block" on the Data page.

## Why

The Data page is the inventory of what a project downloaded: one card per source, with
its provider, licence and files. A project that measures green space and heat reads
several hundred Sentinel-2 and Landsat scenes, and the page says nothing of them,
because the page lists files and a scene is read by window from the provider: no file
is kept.

The earlier design put the three composites ("layers") on this page. The owner's
ruling: a composite is a processed product, not a download, so it does not belong here.
What belongs here is the dataset the scenes come from.

## Goals

- A card per satellite dataset the project read, in the same list and of the same kind
  as the other sources: Sentinel-2 L2A, Landsat Collection 2 Level-2.
- Each card says what was read: for which composite, which period, how many scenes.
- The card says plainly that no file is kept.

## Not in this work

- The composites themselves (size, bands, file): the workflow panel shows them running,
  and the map shows them in stage 4.
- Credits. They do not change.
- The other downloads of urban heat (CHELSA, the LCZ map, GRDI, WorldPop age
  structure). They are files kept with the downloads and the page does not list them
  either; listing them is the file recorder's job (`external_file_reports`), a
  different mechanism, proposed as separate work.

## Approaches

1. **A list of remote reads beside the files, grouped by dataset on the page.** The
   assets response gains `reads`: one entry per layer loader that has a current
   feature, built from that feature (period, scenes), the table that names each
   layer's dataset and the run that wrote it. Chosen: nothing new is stored, no
   loader changes, so no project reruns anything.
2. **Record each read as a file-asset row with no file.** A file-asset row needs a
   storage address, a format and a checksum; a read by window has none, so every
   reader of that table would need to learn a second kind of row. Rejected.
3. **Put the facts on the source row.** Source rows are written at the start of a run
   and never rewritten; the period and the scene count are known only after it.
   Rejected.

## Design

- **Backend** (`api/routes/assets.py`): `AssetListResponse.reads: list[AssetRead]`,
  returned for the raw zone and for no zone filter. One read per layer type with a
  current feature:
  - `layer`: the layer's role (`ndvi_year`, `s2_hot_season`, `landsat_hot_season`);
    the page names it with the messages the workflow panel uses.
  - `dataset`, `attribution`, `license`, `provider`, `source_url`: from the one table
    that already names each layer's dataset (`apply_provisioning`), which is also what
    the layer's source row is written from. The source row's own provider is
    "derived", which is true of the loader and wrong for this card.
  - `period` and `scenes_found`, from the feature. The period's end is given as the
    last day read; the feature stores the day after. The number of scenes with a clear
    pixel is not shown: for Sentinel-2 the layer counts those by satellite pass and
    the scenes found by tile, so the two do not make a ratio (found in review).
  - `ingest`: the run that wrote the feature, as for a file.
- **Frontend** (Data page): reads are grouped by `dataset` into cards that join the
  source list after the file sources. A card's header has the dataset's name and, in
  place of a size, the number of scenes. Open, it shows provider, licence, the link to
  the dataset, one "Read for" line per read (composite name, period, scenes found,
  when), and the sentence that scenes are read from the provider and no file is
  kept. Search covers the dataset, the provider and the composite names. The count
  line counts these cards as sources.
- A layer that found no scene still gives a read, with zero scenes: it says why an
  index has no value.

## Tests

- Route: a project with the three layer features gives three reads with the facts
  above; none without the features; none under a non-raw zone; a no-scene feature
  gives zero scenes; the period ends on the last day read.
- Page: two cards from three reads, the "Read for" lines, the no-file sentence, search.
- Integration: after a real synthetic run the route's reads match the run's scenes.

## Addition: the other data urban heat reads (2026-12-07)

The owner asked for the work this design had set aside. It is built with the same
mechanism, not the file recorder: these datasets are fetched inside the urban heat step,
where `external_file_reports(params)` cannot see them, and a hook that could would change
the loader, so every project would run it again.

- CHELSA is a read of each hot-season layer whose feature says its season came from the
  climate (`season.rule = chelsa_tasmax`); a season set by hand reads none.
- The zones map, WorldPop's age structure and GRDI are reads of `urban_heat`, taken from
  the details of its run that settled last: listed only when that run wrote observations
  from them (`keys_written`). What it tried to read is not enough: a city outside GRDI's
  extent reads the files and writes nothing (found in review).
- Each dataset's name, credit, licence and address are one table beside the layers'
  (`HEAT_DATASETS`), written from what the reader's own module states. Credits are not
  read from it: they stay the `urban_heat` source row's.
- A read not counted in scenes has `scenes_found` null and carries `release`; its card
  shows the release where a satellite dataset shows its scenes, and no sentence about
  files.
