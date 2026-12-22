# 14. Reports are rendered by Typst from a typed context, a layout file and one message catalogue

- **Status:** Accepted — 2026-10-09. The engine and the spatial report's text
  pages ship first; figures, the basemap, the workflow phase, the route and the
  UI download follow.
- **Deciders:** Rossano (owner)
- **Related:** `docs/architecture/13_REPORTS.md`, `src/ghsci/reports/`,
  `src/ghsci/i18n/`, legacy GHSCI `subprocesses/_utils.py` (global-indicators
  08f9614e). ADR 0031 replaced legacy's map colours

## Context

Legacy GHSCI prints a 12-page A4 "spatial" report per city and language: fpdf2
`FlexTemplate` pages laid out from an Excel workbook, matplotlib figures
rasterised into them, and translations held in the same workbook. ghsci must
produce the same report, as close to legacy's as possible, in a way that is
accessible, archivable, reproducible and translatable without code.

Legacy's PDF is untagged PDF 1.4 with `CreationDate=now`, rasterised figure
text, and phrases that stay English in other languages. A port of fpdf2 would
carry those defects; a headless browser would add a service and Chromium to a
box that has neither.

## Decision

1. **Typst renders.** The pinned `typst` PyPI binding compiles
   `templates/spatial/report.typ` into one PDF that claims PDF/UA-1 and
   PDF/A-2a. Fonts are shipped files only (DejaVu Sans Condensed for page
   text and DejaVu Sans for figure text, as legacy; Vazirmatn for Persian),
   system fonts are ignored, the PDF date is the data
   generation's, and the template imports no packages, so the same input gives
   the same bytes anywhere. The compile root is a fresh temporary directory:
   Typst cannot read outside it.
2. **Three layers, each testable alone.**
   - `ReportContext` (`context.py`): typed facts, no words. Its JSON Schema is
     committed and a test fails when it drifts without a `SCHEMA_VERSION` bump.
   - `build_view` (`view.py`): legacy's text rules in one language, through the
     `ghsci.i18n` catalogue and Babel (CLDR) — numbers, percentages, fallbacks,
     the long-title shift and the right-to-left flips.
   - `report.typ`: placement only. It emulates `FlexTemplate` (box height is the
     line height, 1 mm padding, baseline at `y + h/2 + 0.3·size`, priority
     z-order), so legacy's coordinates are used unchanged.
3. **Layout is data.** `layout.yaml` is imported once from legacy's workbook
   (`scripts/import_legacy_report_layout.py`), one element per line with its
   source row. No element position lives in code.
4. **One catalogue for UI and reports.** Report phrases are keys in
   `src/ghsci/i18n/messages/*.json`, translated through the CSV export/import
   commands.
5. **Legacy defects are fixed, each listed** in the deviation register (R-01 to
   R-19) that the parity harness allows; nothing else may differ.
6. **Rendering runs in a subprocess** (`python -m ghsci.reports.render`) that
   writes `<out>.partial` and renames it when complete, so a killed render
   leaves no finished-looking file.

## Rejected

- **fpdf2 (legacy's engine):** no tagged PDF, no bidi shaping of its own.
- **WeasyPrint / headless Chromium:** HTML print layout cannot hold legacy's
  absolute geometry as simply; Chromium is a browser and a service to run.
- **LaTeX:** a large toolchain, slow, and PDF/UA only through extra packages.
- **matplotlib figures:** rasterised text, and a second renderer. Figures are
  drawn by the template from text-free SVG and real text.
- **A renderer interface:** one renderer exists; the seam is one function.

## Consequences

- Reports are accessible (tagged headings, alt text, `/Lang`, decoration as
  artifacts) and archival; veraPDF checks both claims in CI.
- +~86 MB for the `typst` wheel and ~3 MB of fonts; no apt packages, no service.
- `typst` is maintained by one person; the Typst CLI runs the same template if
  the binding stalls.
- CJK reports need fonts a deployment installs; they are not shipped (about
  38 MB). `deploy/install-report-fonts.sh` fetches Noto Sans JP / SC / TC
  (static OTFs, Regular and Bold) pinned by sha256, each release installs them
  and sets `reporting.fonts_dir` (DEPLOY.md), and CI checks every shipped
  language against veraPDF with them.
