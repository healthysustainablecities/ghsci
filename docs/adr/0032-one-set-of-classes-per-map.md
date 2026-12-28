# 32. A map has the same colour classes on every page

- **Status:** Accepted — 2026-12-23
- **Deciders:** Rossano (owner)
- **Related:** ADR 0031 (one file of map colours), `src/ghsci/reports/classes.py`,
  `svelte/src/lib/choropleth/classification.ts`

## Context

ADR 0031 gave the Overview, Analysis and the PDF report one set of colours, but not one
set of values behind them. Density had fixed limits on the Overview, the city's fifths on
Analysis and a continuous scale in print, so the same square was a different shade on
each. In print most maps were also 70 % opaque over a grey satellite picture.

## Decision

1. **The full scale, for the city on the page.** These pages show one city. Density,
   street intersections and surface temperature are classed by the city's own values, a
   fifth of its squares in each class, so every colour is used.
2. **A scale with real ends keeps them.** Shares (access, vegetation cover) are classed
   20/40/60/80 %, and heat vulnerability by its five classes. Fifths would not work for
   vegetation: half of Turin's squares are all green.
3. **The same rule in both programs.** The web app and the report each work out the
   classes, from the same 101 percentiles. `tests/fixtures/class_breaks.json` holds both
   to the same answers.
4. **The benchmark is marked where it falls among the classes**, and at the end of the
   legend when every square is on one side of it.
5. **In print the squares are solid**, and a square of no access is the lowest class
   rather than a hole in the map.
6. **Custom areas are classed as Analysis classes them**: shares as above, density and
   temperature in five equal bands from the lowest area to the highest.
7. **The reader cannot choose others.** Analysis had a palette, a classification method
   and a number of classes to pick. Any choice made its map differ from the Overview and
   the report, and put a one-way palette on a scale with a middle. They are gone.

One map still differs. Walkability runs from -6 to 6 everywhere, in
five classes on the web and as a continuous scale in print.

## Considered

- **Fixed limits for density**, at published thresholds. Cities could then be compared by
  colour, but nothing on these pages compares them, and in one city 82 % of squares would
  share a colour. They are the right choice for a view that puts cities side by side.
- **A continuous scale from lowest to highest.** A few extreme squares take most of it:
  in one city the highest density is 56,000 people per km², and 80 % of squares are
  below 20,400.

## Consequences

- A colour is a rank within the city: a small difference can look large, and the same
  shade in two cities is not the same value. The legend gives the numbers.
- Every report shows as out of date once, until its project is updated.

## Changed 2026-12-28

- **Access has two readings.** Analysis shows either the residents within a distance,
  classed as a share, or the walking distance itself. The Overview shows the walking
  distance, in the same classes, colours and legend as Analysis.
- **The walking distance has fixed limits**: 0.25, 0.5, 1, 1.5 and 2 km, those up to the
  search distance. They are no longer multiples of the distance a share is counted at.
  The last class holds every longer walk, and the squares whose walk is past the search.
  A square's walk is the median over all its street points; one that reaches nothing
  counts as the farthest.
- **The number of classes and the walking limits are in `src/ghsci/colours.json`.** The web
  app and the report read the number; only the web app reads the limits, as the report has
  no walking map. The number holds for shares and for maps classed by the
  city's own values. Heat vulnerability, walkability and the vegetation index stay at
  five, where a limit or the middle class has a meaning of its own.
