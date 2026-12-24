# 31. Every map takes its colours from one file

- **Status:** Accepted — 2026-12-22
- **Deciders:** Rossano (owner)
- **Related:** ADR 0014 (reports), ADR 0027 (value tiles),
  `src/ghsci/colours.json`, `docs/superpowers/specs/2026-12-22-shared-colours-design.md`

## Context

The Overview, the Analysis page and the PDF report each had their own colour scales.
The same measure of the same city was blue on one, green on another and batlow in
print, and on Analysis dark meant little while on the Overview it meant much. The
colours were written in several places, some of them unused.

## Decision

1. **One file.** `src/ghsci/colours.json` holds five scales and says which one each
   metric and layer takes. `ghsci.colours` reads it for the report and
   `svelte/src/lib/colours` for the web app, whose build inlines it. A shared set of
   samples (`tests/fixtures/colour_samples.json`) holds the two readers to the same
   answers.
2. **A colour says what is measured.** `access` is Viridis, `amount` purple,
   `vegetation` green, `heat` yellow to magenta. `midpoint` has two ends, and is used
   only where the middle means something: walkability scores, where 0 is average
   (of the 25 cities, or of the city itself).
3. **Darker means more**, on light maps, dark maps and paper. For a walking distance
   darker means closer, so darker always means better served. Squares past the end of
   the search are the farthest class, at the scale's yellow end: grey reads as no data.
4. **A benchmark is a mark on the legend, not a colour.**
5. *(Dropped by [ADR 0032](0032-one-set-of-classes-per-map.md), point 7.)*
   **The reader may still choose a palette on Analysis.** "By topic" is the default,
   and every other palette also runs from light to dark. Five classes is the default.
6. **The colours stay out of the indicator code.** Nothing under `indicators/` or
   `spatial/` may import `ghsci.colours`: that code is part of what a result's
   fingerprint is made of, and a colour change would recompute every project.
   Lines, points and areas keep the colours of `LAYER_REGISTRY`, which the server
   sends with each layer.

`access` is Viridis without its darkest fifth, which a dark map swallows. Two scales
are ColorBrewer's (Purples, YlGn) without the pale end that a light map swallows. No published two-ended scale we tried is visible on both
basemaps, so `midpoint` is our own, as is `heat`.

Any two of the five classes, and any class and either basemap, are at least 0.07
apart in OKLab, for normal vision and the three kinds of colour blindness. A test
checks it.

## Considered

- **Blues for access** (built first). They stand out more from the light map (0.112
  against 0.077) and leave green to vegetation. The owner chose Viridis, a scale
  readers of science know; the title and legend say which green is meant.
- **Copy the scales into each program, with a test.** Three places to edit.
- **The server sends the colours.** One more thing for each page to wait for, for
  values that change only with a release.
- **Reverse the scales on the dark map.** Esri advises it. Schiewe (2024, 214
  participants) found readers still take dark for more in dark mode, and one measure
  would look different in light, dark and print.

## Consequences

- The report no longer has legacy's colours (batlow), nor its credit for them. Its
  layout is still legacy's; its classes are the web app's (ADR 0032). An area with no value is
  hatched, because no grey is apart from every scale for a colour-blind reader.
- Every report shows as out of date once, until its project is updated.
- On the dark map the darkest class has little contrast with the background; the
  study-area outline and the legend carry it. With more than five classes the closest
  neighbours fall under 0.07.
