# Reports and Outputs

**Status: partly built.** The spatial report's renderer exists: Typst renders
`src/ghsci/reports/templates/spatial/` from a typed `ReportContext` and one
language's view (`context.py`, `view.py`, `render.py`;
[ADR 0014](../adr/0014-report-rendering-typst.md)), with its figures
(`figures.py`), its maps' imagery, frozen once per window from the
deployment's source (`basemap.py`, `reporting.basemap`), and the context
builder (`build.py`): a published generation snapshot and the project's
settings in, the report's `ReportContext` out, every value the project's own.
Each rendering is recorded through the `report_run` port (both editions:
`storage/duckdb/report_run.py`, `storage_postgres/report_run.py`, over migration
`0008_reports.sql`'s tables). The `report_generation` workflow phase renders
them (`phase.py`; see "Triggering reports"), the workspace lists them and
`GET /api/v1/projects/{id}/reports/{report_run_id}` downloads one (see
"Downloading reports"); the Analysis page's Download tool offers one link per
language and, when the report is out of date, missing or failed, makes it again
(the report step alone). Settings › Report edits `reporting` (on or off, the
languages, the city's own text in each, the photographs, the publication
details, the study-area map's layers) and the authors. A report has legacy's two green space pages
and, with urban heat, its two heat pages (see "Green space and urban heat pages" below). After legacy's pages
the report has one of its own, "About these figures" (see "About these figures" below). Not built: the `@report` decorator, the report
registry and report catalog-sync described below. Treat the code references below as the intended
layout, not current files.

**The city card** (`card.py`, `templates/card/`) is the one other Typst
output: the city's headline figures (`api/city_summary.py`)
and the study area's outline on one 800 × 420 pt page, rendered on request
(`GET /api/v1/projects/{id}/city-card?format=png|pdf`) with the report's
shipped fonts, so the card, the Overview and the report print the same numbers.

> **No plotting library.** Figures are drawn by the Typst template from
> text-free SVG (`reports/figures.py`, shapely) and real text, so a report has
> no rasterised words and no second renderer. Report phrases are keys in the
> shared catalogue `src/ghsci/i18n/messages/*.json`.

This document defines how GHSCI produces user-facing reports — multilingual policy reports, validation reports, comparison reports, spatial-distribution figures — without falling back to the procedural script pattern that produced them in the legacy codebase. Reports are treated as a **third kind of typed transformation** alongside loaders and indicators, sharing the same authoring discipline (Pydantic IDL, catalog sync, lineage).

The architectural commitment: **reports are typed, declarative, and catalog-synced.** They are never "scripts that read indicator outputs and produce PDFs."

For loaders, see [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md). For indicators, see [`07_INDICATOR_ARCHITECTURE.md`](07_INDICATOR_ARCHITECTURE.md) and [`08_INDICATOR_AUTHORING.md`](08_INDICATOR_AUTHORING.md). For run-level orchestration that triggers reports, see [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md).

## Why reports need their own contract

The legacy GHSCI codebase generates substantial output: multilingual PDF policy reports, validation reports, comparison reports across cities, spatial-distribution figures with configurable ranges and labels, and reference-comparison overlays against published 25-city benchmarks. In the legacy codebase these are procedural scripts (`policy_report.py`, `analysis_report.py`, etc.). They reach into indicator results, format them, render figures, and write PDFs / HTML / images.

Without an architectural home for reports, the same procedural pattern will reappear in the rewrite. We've already replaced the script-based patterns for ingestion (loaders), feature derivation (loader chaining), and indicator computation. Reports are the last script-based holdout.

The pattern: a report is **a function with declared typed inputs (one or more `IndicatorResultInput`s, optionally `ObservationInput`s and project metadata), a declared output kind, and a kernel that produces a rendered artifact.** This is the same shape as indicators, with two differences:

1. The output is a **rendered artifact** (PDF, HTML, PNG, etc.), not per-feature `indicator_result` rows.
2. Reports have **localization** as a first-class concern (`language` parameter is standard).

## Report contract

```text
@report(
    slug="policy_report_basic",
    name="Basic Policy Report",
    description="Per-city policy report covering walkability, accessibility, and equity indicators.",
    category="policy",
    version="1",

    # Typed inputs — same DSL as indicators
    inputs={
        "walkability": IndicatorResultInput(
            dependency_indicator_slug="walkability_index",
            cardinality="many",  # all features
        ),
        "access_food": IndicatorResultInput(
            dependency_indicator_slug="pop_pct_access_500m_fresh_food_market",
            cardinality="one",   # city-grain aggregate
        ),
        "region": FeatureInput(feature_type_slug="region", cardinality="one"),
    },

    # Localization is first-class
    languages=["en", "es", "fr", "zh"],

    # Output kind
    output_kind="pdf",                       # pdf | html | png | svg | csv | json
    page_size="A4",                          # for pdf
    output_path_template="reports/policy/{slug}_{language}.pdf",

    # Optional reference-benchmark inputs
    benchmarks={
        "ghscic_25_city": "reference_benchmark.ghscic_25_city",
    },
)
def render_policy_report(ctx, inputs, params, language) -> RenderedArtifact:
    ...
    return RenderedArtifact(
        content_type="application/pdf",
        bytes=pdf_bytes,
        metadata={"page_count": ...},
    )
```

The kernel:

- Receives typed `inputs` (same shape as indicators).
- Receives a `language` parameter (one of the declared `languages`; the worker invokes the kernel once per requested language).
- Receives `params` (template-specific tunables).
- Returns a `RenderedArtifact` — bytes + content type + metadata.

The worker (in the orchestration layer, see `12_ORCHESTRATION.md`) persists the artifact as a `file_asset` with `role='report'`, recording lineage to the indicator result sets that produced its inputs.

## Concrete schemas

Pydantic v2 models. Naming conventions per `04_CONFIGURATION_MANAGEMENT.md`, "Naming conventions (canonical reference for all schemas)".

### `ReportSpec` — the `@report` accepted argument shape

```text
ReportSpec  (validated when `@report(...)` is invoked)

  # ---- Identity ----
  slug                              str               # snake_case; stable; public ID
  name                              str
  description                       str
  category                          str | None        = None
  version                           str               = "1"

  # ---- Inputs (typed; same Input union as indicators) ----
  inputs                            dict[str, Input]
                                                      # see 08_INDICATOR_AUTHORING.md
                                                      # "Concrete schemas" → Input

  # ---- Localisation ----
  languages_supported               list[str]         # BCP 47 codes; subset of
                                                      # /catalog/languages

  # ---- Output ----
  output_kind                       Literal["pdf", "html", "png",
                                            "svg", "csv", "json"]
  page_size                         Literal["A4", "Letter",
                                            "A3", "Legal"] | None = None
                                                      # for output_kind="pdf"
  output_path_template              str               # e.g. "reports/policy/{slug}_{language}.{ext}"

  # ---- Parameters ----
  parameters                        type[BaseModel] | None = None

  # ---- Optional reference benchmarks (catalog-bundled) ----
  benchmarks                        dict[str, str]    = {}
                                                      # alias → bundled
                                                      # benchmark data_source ID

  # ---- Implementation reference (set by the decorator) ----
  implementation_ref                str
```

### `RenderedArtifact` — what the report kernel returns

```text
RenderedArtifact

  content_type                      str               # MIME, e.g.
                                                      # "application/pdf",
                                                      # "text/html; charset=utf-8",
                                                      # "image/png",
                                                      # "image/svg+xml"
  content                           bytes             # the rendered output
  filename                          str               # suggested download
                                                      # name; safe-name rules
                                                      # per 17_API_DESIGN.md
                                                      # path-traversal guard
  metadata                          dict[str, Any]    = {}
                                                      # e.g. {"page_count": 42,
                                                      #       "language": "es"}
```

### `ReportRun` — what `GET /api/v1/reports/runs/{report_run_id}` returns

```text
ReportRun

  id                                UUID
  report_slug                       str
  language                          str               # BCP 47
  task_id                           UUID              # FK to orchestration tasks.id
  parameters                        dict[str, Any]    # resolved parameters
  parameters_hash                   str
  input_fingerprint                 str
  scenario_id                       UUID | None       # baseline = None
  status                            Literal["pending", "running",
                                            "succeeded", "failed",
                                            "cancelled"]
  produced_file_asset_id            UUID | None       # FK to catalog.file_asset
                                                      # populated on success
  lineage                           dict[str, Any]    # indicator result sets
                                                      # + observations consumed
  started_at                        datetime
  completed_at                      datetime | None
  duration_ms                       int | None
  code_version                      str
  error                             ProblemDetails | None = None
```

### `Materializer` — interface for report renderers

```text
class Materializer(Protocol):
    """Implemented per output_kind under src/ghsci/reports/renderers/."""

    kind: Literal["pdf", "html", "png", "svg", "csv", "json"]

    def render(
        self,
        *,
        report_spec: ReportSpec,
        inputs: Inputs,           # same shape as indicator kernels receive
        params: BaseModel,        # resolved parameters
        language: str,            # BCP 47
        ctx: ReportContext,       # work_dir, artifacts_dir, logger,
                                  # cancellation_token
    ) -> RenderedArtifact: ...
```

One module per `kind` under `src/ghsci/reports/renderers/`. Adding a new output kind is one PR: a new module + a registry entry + a unit test. No catalog migration.

## Report catalog

Synced into `curated.report_definition` (parallel to `curated.indicator_definition`). Same idempotent sync rules as indicators (see `09_INDICATOR_LIFECYCLE.md`):

- Python registry is the source of truth.
- Sync is fail-fast and atomic.
- Removed reports become `deprecated` if any historical `report_run` references them.
- Catalog drives the public API surface (`GET /api/v1/reports`, `GET /api/v1/reports/{slug}`).

`curated.report_definition` minimum fields:

- `id`, `slug`, `name`, `description`, `category`, `version`, `status`
- `output_kind` (`pdf` | `html` | `png` | `svg` | `csv` | `json`)
- `languages_json` (declared list of supported language codes)
- `parameters_json` (JSON Schema generated from the Pydantic model)
- `inputs_json` (declared typed inputs; same shape as `indicator_input` rows but lighter — reports don't need `indicator_dependency` because they don't compose other reports in v1)
- `implementation_ref`
- `synced_at`

## Localization (l10n) is first-class

The reference codebase produces reports in multiple languages. The architecture commits to localization as a built-in concern, not an afterthought:

- A report **declares** its supported languages (`languages` decorator field).
- The orchestrator triggers **one task per (report, language) pair** when a project apply requests reports.
- The kernel receives `language` as a parameter; the kernel is responsible for using the appropriate translation catalog.
- **Implemented:** the message catalogue is `ghsci.i18n` (`src/ghsci/i18n/`). Messages live in `messages/<BCP 47 tag>.json`, in the inlang message format the UI's Paraglide also reads. They were imported from legacy GHSCI's report spreadsheet by `scripts/import_legacy_report_translations.py`: 179 phrases × 31 languages, of which the 13 legacy marks validated ship (`ghsci.i18n.SHIPPED`).
- A message missing in the requested tag falls back along CLDR's parent chain to English (`es-MX` → `es-419` → `es` → `en`).
- Numbers, percentages and units are formatted by Babel (CLDR), pinned to the version legacy GHSCI uses, so the en/es/ca strings are legacy's byte for byte.
- Translators work in a spreadsheet: `python -m ghsci.i18n export|import` round-trips a CSV.
- Phrases that are ghsci's own, not legacy's (the "About these figures" page), ship in English and Spanish; the
  Spanish are drafts until a native speaker approves them, marked as the app's are, in `messages/es.review.json`
  (`draft` or `approved`). A report in a language without them prints that page wholly in English, numbers and
  day names too, and tags it as English: English phrases around Persian numerals would read in neither. The
  translators' sheet (`python -m ghsci.i18n`) exports such a phrase with an empty cell, and an empty cell imports
  as no translation, never as an empty one.
- Catalogues are **code assets**, versioned with the release, not per-project `file_asset` rows. The decision changed from the earlier design of gettext/YAML catalogues registered as `role='translation_catalog'`: a catalogue's hash entering a report's artefact key gives the same reproducibility without per-project registration. Project-specific narrative text is user data and belongs in the project config.
- Spatial-distribution figure labels, axis labels, and tick labels are localized via the same catalogue; figure config (range, palette, decay function) is locale-independent.

## Report runs

Each invocation of a report (per language, per project apply) creates one row in `curated.report_run`:

- `id`, `report_slug`, `language`, `task_id` (FK to orchestration `tasks.id`)
- `parameters_hash`, `input_fingerprint` (same composition rules as indicator result sets, including `scenario_id`)
- `status` (`running`, `succeeded`, `failed`, `cancelled`)
- `produced_file_asset_id` (FK to `catalog.file_asset` of the rendered output)
- `lineage_json` (which indicator result sets and observations contributed)
- `sources_json` (`results`: the published indicator output it prints, by id and by the SHA-256 of its record, which names the data preparation behind it; ADR 0030)
- `started_at`, `completed_at`, `code_version`

Reports use the same duplicate-run guard as indicators: a report run keyed on `(report_slug, language, input_fingerprint, scenario_id)` in `status IN ('running', 'succeeded')` is reused on retry.

## Triggering reports

**Built:** `report_generation` is the third workflow phase, after indicator
computation. It runs in the API process (`workflow.phase_thunks.report_thunks`
-> `reports.phase.ReportPhase`), against the current data generation:

1. it brings the generation snapshot up to date with the published results (a
   file whose inputs are unchanged is kept or linked, `25_ANALYTICS_SNAPSHOTS.md`)
   and builds the context from it (`build.build_context`), reading the results computed on
   the project's network (`street_network.profile`); configured files
   (photographs, boundary layers) are staged through the uploads sandbox into a
   directory removed once the context is built;
2. the maps' imagery is frozen once per window beside the PDFs
   (`reports/<generation>/basemap-<key>.jpg` + a STAC Item carrying its credit,
   the day it shows and the scenes it came from) and hard-linked into a later
   generation that draws the same window, so a re-run fetches nothing and
   prints the same imagery. By default it is one clear
   day of Copernicus Sentinel-2 from Earth Search (scenes under 1% cloud and
   the highest sun first, then checked over the window by the scenes' own
   cloud classification), the same day for every map of the report. The
   first window fetched picks the day, then the others are fetched together. A
   window whose fetch fails is drawn on white; when the first fails, the others
   don't try. The phase still succeeds;
3. one required `materialize` task per configured language
   (`report.spatial.<tag>`) renders in a subprocess (60 s timeout, 4 GiB address
   space) to `reports/<generation>/spatial.<tag>.<revision>.pdf`, the revision
   a digest of everything the PDF is made of, so an unchanged report is not
   rendered again, and one an earlier generation rendered is linked from it
   (the printed date is when its results were published, not
   when the snapshot was rewritten); each is registered as a `report` file
   asset and recorded as a `report_run`.
4. after a run that succeeded, retention: a generation's reports go when its
   snapshot does (`spatial_serving.snapshot_retention`; `0` keeps every
   generation), and in the current generation each language keeps its newest
   two renderings, this run's and the one before (a reused rendering is
   touched, so it counts as this run's). A pruned report's download answers
   404.

A language that cannot be rendered fails its task with an incident and the
phase with it. Chinese and Japanese render with the fonts a deployment installs
(`reporting.fonts_dir`, set by each release; `deploy/install-report-fonts.sh`,
`DEPLOY.md`); without them their task fails this way. With `reporting.templates: []` the phase has no tasks and
succeeds having rendered none. The phase's fingerprint (`reports`) is the
settings the report itself reads: its own text, the project's name and authors,
the datasets it cites and how the analysis it describes was set up. Editing the
report's text makes only the report out of date; new results reach it as the
indicator phase's new output. It emits
OpenLineage `START` and terminal events like the other phases.

**Downloading reports (built).** `AnalysisState.reports` is the report phase's
own verdict (current, stale, running, failed, or missing with
`missing_report`). It is not part of `overall_status`, which describes the map
and the results: a report out of date is updated from the report itself
(the Download tool's "Update report": the report step alone). The workspace
manifest's `reports` lists the current publication's renderings, one per
language (`report_id`, `language`, `download_url`), read from its tasks in the
control plane, so the list survives a run holding the project database and is
kept while out of date or being replaced, as the layers are.
`GET /api/v1/projects/{id}/reports/{report_run_id}` (project read) serves a
succeeded run's PDF as an attachment, or inline with `view=true` (the
workspace item's `view_url`: the Download tool's and the Overview's "View" open
it in a new tab, in the browser's own PDF viewer; the API's security headers do
not stop that viewer), not gzipped, with an immutable cache
header (a run's file is named by its inputs and never changes). It answers 404
for a run that is not this project's or did not finish, for a file that was
pruned, and for any file outside the project's `reports/` directory; and 409
while a run holds the project database.

The rest of this section is the original design. In an orchestrator-driven apply (`12_ORCHESTRATION.md`), reports are **leaf tasks** in the DAG: their dependencies are the indicator compute tasks that produce their `IndicatorResultInput`s. A project config snapshot's intent declares which reports to render and in which languages; the orchestrator expands `(report_slug, language)` pairs into individual tasks at apply time.

Reports can also be re-triggered independently of a full apply:

- `POST /api/v1/projects/{id}/reports/{slug}?language=en` returns a task id. The orchestrator creates a tiny single-task run of `kind='report_generation'`. Inputs are read from current canonical state.

## Output kinds and rendering

V1 supports six output kinds (`OutputKind = Literal["pdf", "html", "png", "svg", "csv", "json"]`):

| Kind | Implementation hint | Typical use |
|---|---|---|
| `pdf` | A typed renderer (e.g. `weasyprint` from HTML, or `reportlab` directly) inside the report kernel. Page size declared. | Policy reports, comparison reports |
| `html` | Standalone HTML+CSS bundle, suitable for embedding or offline viewing. | Interactive in-browser report previews |
| `png` | Single-figure raster output. | Spatial-distribution figures |
| `svg` | Single-figure vector output. | Web-embeddable figures |
| `json` | Structured machine-readable summary. | Notebook / API consumers; downstream comparison feeds |

Each renderer is implemented in `src/ghsci/reports/renderers/` and shares the same small interface. Adding a new output kind is a renderer module + a registry entry; no schema migration. This mirrors the indicator materializer interface (`10_INDICATOR_EXECUTION.md`, "Materializer interface").

## Cross-project / comparison reports

Comparison reports (city-vs-city benchmarking) are a v2 concern but the surface is reserved:

- A report's `inputs` may declare `cross_project: true` to consume indicator results from multiple projects.
- v1: rejected at sync time (cross-project reads not yet implemented in serving views).
- v2: a `MultiProjectIndicatorResultInput` typed input; comparison serving views aggregate across projects.

This is a **v2 surface reservation** — the column / typed-input is documented now so v1 reports do not paint into a corner; cross-project behavior itself ships when multi-project deployments demand it. (Distinct from scenarios, whose *data model* is implemented in v1 though the authoring API is parked — see `14_SCENARIO_ARCHITECTURE.md` "Status".)

## Green space and urban heat pages

**Built.** `layout.yaml` is legacy's `spatial_ee` sheet (branch `earth-engine`), which adds four pages
before the back page. A page prints only when its map exists (`view._OPTIONAL_PAGES`), so a project
with no green space or heat values has legacy's twelve, unchanged, and its report is not rendered
again.

| Page | Map | Its sentence |
|---|---|---|
| 12 | `grid_green_cover_pct`, on the `vegetation` scale | `green_cover_pct` |
| 13 | `pct_access_500m_large_public_green_space_score`, with the large public green spaces on top; a square with no access is the lowest class | `pop_pct_access_500m_large_public_green_space_score` |
| 14 | the grid layer `lst_c` (data, not an indicator), the `heat` scale in fifths of the city's squares, in °C or, for five countries, °F; drawn only when the project computed temperature | the hot season, last day inclusive |
| 15 | `urban_heat_guhvi_class`, five boxes from Low to High | `pop_pct_urban_heat_guhvi_class_5_most_vulnerable` |

Each map is on the scale the web app draws the same measure on (`ghsci.colours`,
[ADR 0031](../adr/0031-one-file-of-map-colours.md)) and in the same classes
(`ghsci.reports.classes`, [ADR 0032](../adr/0032-one-set-of-classes-per-map.md)), not in legacy's.

One other deliberate difference from legacy: its green map draws annual NDVI at 50 m, and ghsci's draws
each cell's green share, because reports draw grid cells and keep no raster. The sentence is
legacy's, and the figure in it is the same quantity. The class 5 sentence is true within one city:
by construction about a fifth of its area is class 5, so it must not be compared between cities.
Without a deployment's GRDI copy, page 15 is left out.

## About these figures

**Built.** The spatial report's last page (`reports/about.py` builds its `ReportAbout`, `view._about` its
text, `report.typ` draws it after legacy's pages) states how the figures were made, from what records
the results and the data already keep, nothing computed again:

| Line | From |
|---|---|
| Method | each published result set's `lineage_json.methodology` (`methodology_identity`): its label, and the SHA-256 of its rules, or "the SHA-256 of its rules was not recorded" for a set computed before that record |
| Software | the result sets' `code_version` (`<git sha>/<package version>`). No DOI: the software has no citable release yet, and none is invented |
| OpenStreetMap replication time | the OSM run's prepared extract (`prepared_osm.source_replication_timestamp`, the PBF header's `osmosis_replication_timestamp`); "not recorded" when the extract's header has none |
| Public transport timetables | each feed's name, then the hours and days the GTFS run measured (`time_window`, `service_days`) |
| Population data | the dataset the population run was certified as, with the year of the epoch a fetch read |
| Data retrieved | the day each input was fetched, from the record of the data preparation the results were computed from (`catalog/vintages.py`, `workflow/provenance.py`); the study area and custom areas are left out. Only with such a record |
| Analysis grain | the grid's cell size (`aggregation`), with its stated sensitivity: walkability fell 55% in Monaco from 100 m to 250 m cells (METHODOLOGY_DECISIONS.md, decision 2), so cities compare only at one cell size |
| Green space and urban heat inputs | what those runs recorded in `details_json`: the year and Sentinel-2 scene count, the hot season and both scene counts, the zone map's version, WorldPop's release and year, and GRDI's version. Only with such a run |
| Data credits and licences | the attribution registry (below) |

Each source's run is the one the report's data-preparation phase made or reused, else the newest that
succeeded. A context without the page (the parity harness's, from legacy's results) prints legacy's pages
alone.

## Citing data: one attribution registry over `data_source`

**Built.** `ghsci.catalog.attribution` is the one registry every place a project's figures leave the
application reads: the report's "About these figures" page, the result and layer downloads
(`17_API_DESIGN.md`), the generation snapshot's GeoParquet files (`25_ANALYTICS_SNAPSHOTS.md`) and the
results map's attribution control, through `GET /api/v1/projects/{id}/attribution`. It credits the
project's `catalog.data_source` rows by role:

- **OpenStreetMap**: "© OpenStreetMap contributors", ODbL-1.0 with its address, the ODbL's notice
  ("Contains information from OpenStreetMap, which is made available here under the Open Database
  License (ODbL).") and the copyright page.
- **Population**: the slot row is deliberately generic, so the credit is the dataset the run was
  certified as (`population_certification`): GHS-POP and WorldPop with their DOIs. A custom raster is
  credited as its settings state it; a raster proven to be no product, under a preset, is not credited
  as that product.
- **Timetables**: one credit per feed, its licence as the feed's settings or the Mobility Database
  (`urls.license`) state it, or "licence not stated"; never a guess. `data_source` holds a single GTFS
  row for all the feeds, frozen with the first feed the project registered, so the feeds come from the settings
  the generation was computed with; where those are not at hand (the snapshot's files, which hold no
  timetable data) no timetable is credited.
- **Reference benchmarks** (the 25-city walkability reference): as registered.

The region and the derived chain links (network, sample points, POIs, open space) are the project's own
inputs: nothing upstream to credit.

The rest of this section is the original design.

Reports must cite, attribute, date, and license the data they render. The architecture supports this with **typed columns** on `catalog.data_source` (per [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md), "`catalog.data_source`") rather than free-form JSON blobs. Report kernels read these columns directly:

| Field | Used in report for |
|---|---|
| `title`, `short_name` | Figure captions, "Data" sections, table-of-contents entries. |
| `citations_json` | "References" section (multi-citation: data citation + methodology paper). |
| `attribution` | Footer: "© ..." line. |
| `license` | Compliance footer (SPDX preferred). |
| `methodology_url` | "Further reading" link. |
| `coverage_temporal_from` / `_to` | Period the data describes — distinct from `retrieved_at`. Important for academic reproducibility. |
| `coverage_spatial` | Map captions, scope notes. |
| `upstream_version` | Reproducibility line: "GHS-POP-2023A; retrieved 2024-03-15". |

These values flow into `data_source` from the user's `SourceSelection.metadata` merged over the selected `preset`'s `metadata` (catalog-shipped, from `catalog.dataset_preset`) at apply time, then **frozen into the snapshot** so re-rendering an old snapshot's report cites the original metadata even if the catalog preset has since been updated.

This is the architectural payoff of separating **provenance / loading params / dataset metadata** in [`04_CONFIGURATION_MANAGEMENT.md`](04_CONFIGURATION_MANAGEMENT.md): reports get a clean, typed surface to cite without parsing JSON or importing arbitrary loader-specific keys.

## Reference benchmarks

The reference repo's 25-city `p25/p50/p75` reference values (`indicators.yml`, `report.accessibility.*.ghscic_reference`) are consumed by reports as benchmark overlays.

In the new architecture:

- Reference benchmark datasets are registered as `data_source` rows with `integration_role='reference_benchmark'`.
- Their values land as `curated.observation` rows on synthetic benchmark features (e.g. a `benchmark_25_city` feature type).
- Reports declare a `benchmarks` map in the decorator (alias → reference dataset slug); the worker resolves these as `ObservationInput`s under the hood.
- The benchmark vocabulary is just data; it is not a separate architecture concept.

## v1 / v2 line

| Item | v1 posture | v2 |
|---|---|---|
| `pdf`, `html`, `png`, `svg`, `csv`, `json` output kinds | All six v1. | Add interactive dashboards, video figures if needed. |
| Localization (l10n) | First-class; languages declared per report; one task per (report, language). | Same. |
| Cross-project / comparison reports | Surface reserved; reads rejected at sync. | Implement multi-project serving + `MultiProjectIndicatorResultInput`. |
| Eager vs lazy report rendering | All reports render eagerly as part of an apply (the legacy behaviour). | A `trigger: eager|lazy` field per report similar to materializations. |
| Custom renderers (third-party) | Builtin renderers only; `implementation_ref` reserves the boundary. | Open the boundary when third parties contribute. |
| Translation catalogs as loader-config assets | Required v1 (snapshot-pinned). | Same. |

## Cross-references

- [`07_INDICATOR_ARCHITECTURE.md`](07_INDICATOR_ARCHITECTURE.md) — same layered model and authoring discipline; reports are the third leg of the typed-transformation triad (loaders → indicators → reports).
- [`12_ORCHESTRATION.md`](12_ORCHESTRATION.md) — report tasks are leaf tasks in the apply DAG; one task per (report, language) pair.
- [`06_CANONICAL_DATA_MODEL.md`](06_CANONICAL_DATA_MODEL.md) — `report_run` table follows the same idempotency / fingerprint / lineage conventions as `indicator_result_set`.
- [`14_SCENARIO_ARCHITECTURE.md`](14_SCENARIO_ARCHITECTURE.md) — reports are scenario-aware via the same `scenario_id` propagation through the loader/indicator chain.
- [`05_DATA_PIPELINE.md`](05_DATA_PIPELINE.md) — translation catalogs registered as loader-config assets.
