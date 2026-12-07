# Run details: data preparation in two stages

Short design. Approved by the owner on 2026-12-07, after mock-ups.

## Why

The run's Details panel listed data preparation under four headings: Setup, Sources,
Layers, Processing. The owner's words: the distinction between layers and sources "is
not understandable and does not fit the overall picture". The headings sorted steps by
what kind of technical thing each is, and "Layers" is neither a source nor a process to
a reader. A stopped run also kept a row spinning (1 h 4 min and counting, beside a card
that said "Stopped · 17 m 38 s") and called the rows that would never run "Queued".

## Goals

- A reader sees at a glance where a run is and what each row is.
- Nothing spins and nothing waits in a run that has stopped.

## Approaches

1. *By theme* (Study area, Population, Streets, Destinations, Green space, Urban heat),
   as the map's layer panel groups its layers. Drawn first and set aside: grouping by
   subject is how tools present a catalogue of data (Dagster's asset groups), not a run
   in progress.
2. *Two stages, "Get data" then "Build".* Chosen, at the owner's suggestion ("sources and
   process"). It is how tools show a run: GitLab draws a pipeline as its stages with the
   jobs of each under it, and Fivetran splits every sync into Extract, Process and Load.
3. *One list in running order.* Sixteen rows with no landmark, in an order that changes
   from run to run.

## Design

- **Two stages, numbered, each with its count:** "1 · Get data" (4 of 7) and "2 · Build"
  (0 of 9).
  - *Get data* is what comes from outside the app: the boundary and the custom areas the
    project names, the three downloads (OpenStreetMap, Population, Transit timetable) and
    the satellite images. The Data page lists Sentinel-2 and Landsat as sources, so the
    two agree. The satellite rows also composite their images, which is why one can take
    long; to the reader they are still what is fetched.
  - *Build* is what the app makes from it.
- **A row is named by the thing it gets or makes**, in a few words and with no subtitle
  (the owner's ruling: "just say what it is"): the stage title says what is done to it.
  "Map features", "Population grid", "Street network", "Sample points", "Destinations",
  "Transit stops", "Open spaces", "Greenness per grid cell", "Heat data per grid cell".
  The last two replace "Measure vegetation greenness" and "Measure urban heat", which
  read as indicators; they are the values the indicators are computed from.
- **Fixed order within a stage**, so a row is always in the same place.
- **A stopped phase runs nothing.** A step it left marked as running says "Stopped",
  without its clock and without the red cross, which stays the mark of the step that
  failed; a step that never started says "Not run", the word a skipped step now uses
  too. The indicator groups of a stopped "Compute indicators" follow the same rule
  (found in review).
- The satellite rows each name their satellite: "Sentinel-2 images, year", "Landsat
  images, hot season", "Sentinel-2 images, hot season".
- A download that found its file already here says "Cached". ("Already downloaded"
  was tried and was too long beside the durations of the other rows: the owner's
  ruling.)

Frontend only: the grouping (`workflowModel.loaderGroup`), the names and order
(`workflow/vocabulary.ts`) and the row's status (`workflow/model.ts`).

## Not in this work

- Why a step can stay marked as running in the database after its phase has stopped. The
  panel no longer shows it as running; the record is a backend matter of its own.
- The "Compute indicators" card, which stays grouped by topic.
