# Settings and walking distance map: design

Status: agreed with the owner in mockups on 2026-12-28, revised after two adversarial reviews the same day.
Mockup: a local scratch page, not in the repository.
Assumes pull request 1138 (`fix/settings-not-lost`) is merged first.

Order of work: two pull requests. A (maps) first, then B (Settings).

## Principles

- Clear, standard labels. No "legacy", no jargon, no subtitle that states the obvious.
- No section that holds one item with the section's own name.
- One component per kind of input, one place per value. No compatibility layers: projects may be recomputed.
- The full project file stays the complete interface. The pages show what people really choose.

## A. Access maps

1. An access indicator in Analysis has two views, "Within 500 m" and "Walking distance", chosen with a switch inside the
   distance control over the map (`AccessDistanceControl`) and kept in the page address. One map at a time.
   The control stays one line: "Within | Distance" as two quiet words, then either the slider with "500 m · 6 min" and
   the city's percentage (as today), or a small chart of how residents are spread over the walking distances, in the
   map's colours, like the walkability one. Pointing at "Residents" opens the large chart. Its title: "Walk to the nearest
   convenience store", and under it "Share of residents at each distance". No "typical" or median figure: half
   is an arbitrary threshold (owner).
   Reuse, no second chart: `DistributionChart`, `distributionBars` and `MapControlBar` as they are; `MetricDistribution` is not
   used, because it needs a published city figure for its headline. Bars of 125 m (they end on every class limit), the last
   one beyond the search distance or 2 km. The counts come from the same new server answer as the legend's shares
   (point 8), asked for with other limits.
   Not for "Daily living amenities nearby" (a count, not one destination) nor for an indicator without data.
2. Rule: a square's walking distance is the median over ALL its street points; a point that reached nothing counts as
   farthest. Today `raster_cell_values("distance")` leaves those points out. Measured on 10 local cities and 3
   destinations: 0 to 2.4 % of squares change class, always from better to worse. The Overview map changes with it.
   Work: a new raster key in `rasters.py`. No project is recomputed: `access_views.py`, part of the shared code identity,
   loses its unused old rule in part B, which recomputes everything once anyway.
3. Drawing: a second raster for squares with no result; the case where only that raster exists; hover in metres or km, with
   "More than X km" (not "none within": some of the square's street points may have reached one); "no street" stays blank.
4. My own areas: the same switch, coloured by the area's median distance (`statistic=median_distance`), which the
   API has and the web app does not ask for yet.
5. Colours: the `access` scale in both views, dark = good access.
6. Legend, on every map with colour classes in Analysis and Overview:
   - bottom-left corner; title "Residents within 500 m (%)" or "Walking distance (km)" (owner's wording);
   - one joined bar with an outline, limits under the joints, a thin line at both ends;
   - an icon ("Show classes") opens: the full name, each class with its share of squares and residents, and
     "Uncoloured squares have no street to measure from.";
   - the information button says how a square's percentage is made: the share of its street points, not a head count.
   - everything the present legend has stays: out-of-date mark, information, hide, opacity, benchmark mark, whole city.
   - buttons 44 px on touch; on a phone it starts closed.
7. Limits of the walking distance: 0.25, 0.5, 1, 1.5, 2 km, only those up to the search distance. The last class is
   ">{last limit}". With a search distance above 2 km the open table says that it includes "nothing found within X km".
   The Overview uses the same limits instead of multiples of the threshold. Update ADR 0032 and `topics.test.ts`.
8. Shares per class for the view on screen (any slider distance, and walking distance) come from the server: the present
   counts are only those of the published 500 m result. The access view answer gets them. No other number is shown.
9. Number of classes: `"classes": 5` and `"walking_distance_km"` in `src/ghsci/colours.json`, read by web and report.
   `classes` drives percentages and maps classed by the city's own values. Pinned at 5: heat vulnerability, scales
   centred on 0 (walkability) and vegetation (a limit falls on 0.2). Walking distance has its own list: five limits, six
   colours.
10. "Residents", not "people", in labels.
11. Check the pale end of the scale on the real light background before finishing (1.15:1 against the mockup's).

## B. Settings

0. First step: read which settings the live projects use, before removing any.
1. Seven flat pages: Project; Study area; Data sources; Pipeline; Indicators; Report; Reset and delete. One map from
   setting to page and anchor, used by the setup check, the error messages and the guides.
2. Saving: as you go. The present messages stay for an unreachable server and for changes made elsewhere ("Load the latest" /
   "Keep mine"). A run uses the last saved values, and the page says so when a value is invalid. Leaving with an
   invalid value asks first.
3. The bottom line uses the run bar's own status, in this order: a value not saved; a file missing; results out of date
   ("Update analysis"); only the report out of date ("Update report", report phase only); up to date.
4. "Needed": a choice that still lacks its file or place is marked on the row, in the page list and in the bottom line, and
   stops the run. The study area is picked from the search results, a typed name is not enough; the states "no match" and
   "no boundary" stay. Country is asked for when the study area cannot fill it.
5. Default of a value = the default of the project's grid, from one function that "Restore default settings" uses too; the
   rest comes from the served schema. The page never calls a new project's own values "changed".
6. Kept from the present pages (missing from the first mockup): project description; boundary by coordinates, pasted
   WKT/GeoJSON or drawing, "restore previous", its area; for own areas the layer, the row filter, the coordinate system of
   a file without one, the count and the overlap note; the grid's estimate and "too fine" warning, and the two older
   grids for projects that use them; several timetables, each with link, licence, days and Remove; photo
   descriptions; filter and source of each report boundary; checks and download of the project file; the switch that
   merges intersections.
7. Hints that change with the choice: one per population source; an uploaded population file on a worldwide grid must
   have 100 m cells in World Mollweide, checked at upload; the standard grid leaves out points in parks and
   where nobody lives.
8. Travel mode leaves the page: cycling and driving are refused by every indicator run (`planner.py:284-291`). That error
   message must stop naming a page that no longer exists.
9. Indicators: checked = shown in Analysis. The page says that all are still calculated and that the report does not
   change. The `off` state goes. While a search is active there is no topic checkbox. Nothing found and nothing shown
   have their own message, the second with a link back. "Restore defaults".
10. One `FileField` for every upload, with name and size stored for all kinds (today only two), progress and cancel (needs
    `XMLHttpRequest` with the same sign-in and language handling as `client.ts`). Remove stops using the file; it does not
    delete it, because snapshots may need it. The project file (YAML) uses the same field but its own rule: it is read, not
    uploaded.
11. Reset and delete: "Restore default settings" lists what goes back, including grid, buffer, timetable days and chosen
    indicators; it stands apart from "Delete results", "Delete data and results", "Delete project".
12. Only in the project file: simplify graph, unconnected streets, smallest part, one sample point per cell, which points are
    left out, travel mode and the second walking network, parameters of single indicators, other OpenStreetMap sites,
    destination files. One that differs from its default is a row on the page, "Set in the project file", with Reset.
13. Removed: gradual access score and slope (moved here from part A), compute switch, leave out duplicate points, contact
    fields and project address, round population, hide sparsely populated cells.
14. How removing works: one step per field in `settings/draft.py`: `access_scores.scoring`/`slope`, the same inside
    `indicators.overrides[*]`, `sample_points.dedup_coincident`, `population.round_value`/`threshold`,
    `documentation.contact_*`/`project_url`, `sources.custom_data`; `indicators.display: off` becomes `hidden`. Running a saved
    snapshot again goes through the same step (today it does not and would fail), with a test on an old snapshot. A project
    file from before is still refused, with a message that names the lines to delete.
    Every project shows "out of date" once after this, and its next update prepares all its data again, because the settings
    models are part of every loader's code identity. A project scored with the gradual score must not show its old figures
    as "within 500 m" until it is updated.
15. Phone: rows and buttons 44 px; the bottom line stays in view whenever something is not saved or missing.

## Proposals for the owner

- Remove the custom data source until it is built.
- Take "Curated integrity" off the page (its server routes stay): "Delete data and results" and a new run replace the damaged files too.

## Considered and not taken

- Another title for the squares' percentage ("Street points within 500 m"): the owner chose "Residents", as the original
  GHSCI does. The information button gives the exact meaning.
- "Parameters" or "Methods" as the page name: the owner chose "Pipeline".
- "Closer"/"Farther" at the ends of the walking bar: the kilometres already say it.
