# Shared map colours: design

- **Date:** 2026-12-22
- **Status:** draft, waiting for the owner's approval
- **Delivery:** one pull request

## Why

The Overview, the Analysis page and the PDF report each choose map colours on their own, so one measure can read in opposite directions. The report's text and layout follow legacy; its colours are legacy's too.

| Measure | Overview: highest value | Analysis: highest value | PDF: highest value |
|---|---|---|---|
| Vegetation cover | dark green | yellow | near-black green |
| Surface temperature | dark purple | yellow | pale pink |
| Heat vulnerability | dark purple | yellow | pale pink |
| Population density | dark blue | yellow | pale pink |

Causes in the code:

- Overview: four lists in `svelte/src/lib/components/project/home/profile.ts`.
- Analysis: one palette for every measure, Viridis by default (`components/layers/palettes.ts`, `paint.ts`).
- PDF: batlow, or two end colours per map (`src/ghsci/reports/figures.py`).

## Goals

1. One file holds every scale and says which measure uses which. The web app and the PDF both read it.
2. A measure has the same colours and direction on the Overview, on Analysis and in the PDF.
3. A new measure gets a scale from its topic, with no colour code.
4. Every scale is checked automatically for colour-blind readers, both map themes and print.
5. The duplicate and unused colour code is deleted.

## Not goals

- Interface colours (`app.css`), place-category colours (`poiCategories.ts`), and the report's page design, study-area pink and access chart layout.
- The sea in the temperature map: its own change.
- Merging the three legends. They label differently: class ranges with counts, layer ranges, and named walking classes.
- New dependencies, or a design-token system.
- Any indicator value or stored result. No file under `src/ghsci/indicators/` or `src/ghsci/spatial/` changes: an edit to either makes every indicator of every project recompute.
- The layer colours in `src/ghsci/spatial/layer_registry.py`, for that reason. They stay the one source of line, point and area colours, and the web app's copies of them go. Twelve of them are never drawn; they can go when that file next has to change.

## Rules

1. **A colour says what is measured.** One scale per kind of quantity.
2. **Darker means more**, in both themes and in print. For walking distance, darker means closer, so darker always means better served.
3. **A midpoint scale is used only where the middle means something:** scores where 0 is average.
4. **A benchmark is a mark, not a colour.** The PDF already marks its target with a triangle on the colour bar. The Overview legend gets the same mark.

Evidence for rule 2: Schiewe (2024, 214 participants) found "dark is more" still the most common reading in dark mode, less strongly than on light maps. Esri advises the reverse on dark basemaps. We follow the study, because a reversed scale would change a colour's meaning with the theme. Both were read in summary, not in full.

## The scales

Five colours each, low to high. Other class counts are read off the straight line between them.

| Scale | Used for | Colours |
|---|---|---|
| `access` | access shares and scores, daily living, walking distance (reversed) | `#fde725 #7ad151 #22a884 #2a788e #414487` (Viridis, without its darkest fifth) |
| `amount` | densities, counts, people | `#c9c9e2 #a6a4ce #857fbb #6950a3 #501f8c` (Purples, 32 to 90 %) |
| `vegetation` | green cover, NDVI | `#b9e294 #76c477 #379d54 #0d713b #004529` (YlGn, from 34 %) |
| `heat` | temperature, heat vulnerability and its inputs | `#fbdc8f #f7a94f #e86f45 #c03a55 #96296d` (the Overview's, unchanged) |
| `midpoint` | walkability scores, 0 in the middle | `#8f4205 #d98f3f #eedba6 #74a3d4 #2b5096` |

Smallest colour difference (OKLab distance), taking the worst case of normal, red-, green- and blue-blind vision. The Overview's present minimum is 0.07.

| Scale | Between any two of 5 classes | From either basemap |
|---|---|---|
| access | 0.105 | 0.077 |
| amount | 0.110 | 0.121 |
| vegetation | 0.101 | 0.104 |
| heat | 0.095 | 0.086 |
| midpoint | 0.185 | 0.079 |

**Where they come from.** `access` is Viridis and two are ColorBrewer scales, all already in the app through d3-scale-chromatic. The part a basemap swallows is cut: Viridis's darkest fifth, ColorBrewer's palest third. No published midpoint scale tried (BrBG, PuOr, RdBu, RdYlBu) passes on both maps, as their middles are nearly white, so `midpoint` is our own. `heat` stays as the Overview has it: at seven classes its closest neighbours are 0.063 apart, against 0.034 for ColorBrewer's YlOrRd. An earlier draft tuned all five by hand; published scales pass the same checks and can be cited.

**A known weakness.** On the dark map the darkest class of `amount` and `vegetation` has little contrast with the background (under 2 to 1); on the light map the palest class of `access` has (1.1 to 1). The study-area outline and the legend carry it. Reversing the scales on the dark map would fix this, but one measure would then look different in light, dark and print.

**More than five classes.** A reader can choose up to nine classes on Analysis, where the closest neighbours fall under 0.07. No scale of one hue family avoids this; Viridis falls to 0.057 at nine. So Analysis opens with **5 classes instead of 7**, as the Overview has, and the 0.07 rule holds for the default. A saved choice of 7 stays.

**Why access stays Viridis.** Blues were built first, to leave green to vegetation. On the finished pages the owner preferred Viridis (2026-12-23): both follow current guidance, and only the direction, which differed between pages, had to change. The cost is that green has two meanings, told apart by the title and legend.

## Which measure gets which scale

By topic, with exceptions by metric:

| Topic | Scale | Exceptions |
|---|---|---|
| access | access | none |
| density | amount | none |
| city_profile | amount | none |
| green_space | vegetation | none |
| urban_heat | heat | `pct_urban_heat_guhvi_measured` (how much was measured): amount |
| walkability | access (shares meeting a target) | `sp_walkability_index`, `all_cities_walkability`, `z_local_daily_living`, `z_local_nh_population_density`, `z_local_nh_intersection_density`: midpoint |

The heat topic's "limited adaptive capability" rises as things get worse, so it belongs on `heat`.

Map layers of data:

| Layer | Scale |
|---|---|
| `population`, `heat_pop_density`, `heat_albedo`, `heat_ndbi` | amount |
| `ndvi_year`, `heat_ndvi` | vegetation |
| `heat_lst`, `heat_lcz_rank`, `heat_vulnerable_pct`, `heat_child_dependency`, `heat_hdi_deprivation`, `heat_infant_mortality` | heat |

Lines, points and areas (`region`, `open_space`, `network`, `pt_stop`, `poi`, `sample_point`) keep today's single colour, which the server already sends with each layer. The study-area blue is also needed where no layer is loaded, so the shared file holds it, and a test keeps the server's copy equal.

**Class limits for the midpoint scale.** Analysis classes depend on the city's values, so 0 would drift off the middle colour. The midpoint metrics get fixed limits, as percentages have: -6 to 6 for the two walkability scores (the PDF's range) and -3 to 3 for the three components, in five equal classes. Heat vulnerability is a class from 1 to 5, so Analysis gets five classes too, one per value. Without this, five classes by rank merge 4 and 5 in Turin. This changes the class limits of those five maps on Analysis, not their values. The small distribution chart above the map keeps its own limits. The legend writes the end classes as "under -3.6" and "3.6 or more", since values can pass the limits. Custom areas use the same limits, so areas of one city that score alike can share one or two colours, where today they are spread over the whole scale.

## Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **A. One JSON file in the Python package, read by both sides** | The web build reads a file outside `svelte/`. It already does this for `i18n/languages.json`, and the release script and CI rules already allow for it. | **Chosen** |
| B. One table in the web app, a copy in Python, a test comparing them | Two copies, which is the problem being fixed. | Rejected |
| C. The server sends colours with every map | Colour becomes part of the API and of stored data; a new shade would need an API change. | Rejected |

This fits the standing rule that display choices stay out of the data store: the file is display configuration, and nothing in a database holds a colour.

## How it works

`src/ghsci/colours.json`:

```json
{
  "scales": { "access": ["#afd1e7", "..."] },
  "topics": { "access": "access", "density": "amount" },
  "metrics": { "sp_walkability_index": { "scale": "midpoint", "range": [-6, 6] } },
  "layers": { "heat_lst": "heat" },
  "study_area": "#0ea5e9"
}
```

- **Web:** `vite.config.ts` inlines it as `__COLOURS__`. One module, `svelte/src/lib/colours/`, answers three questions: the scale of a metric, the scale of a layer, and `n` colours of a scale.
- **Python:** `src/ghsci/colours.py` loads it and answers the same for the report.
- Both read a colour off the scale with the same rule, and one shared test table holds both to it.

### Analysis page

- The palette setting gains **By topic**, the new default. The nine palettes stay as a personal choice, and apply to every map on Analysis as today.
- The five Viridis-family palettes are flipped so that darker means more there too.
- The setting is stored under a new name (`mapColours`), because the old one cannot tell a choice of Viridis from the default. **Everyone starts on By topic once;** other map settings are kept.
- The Overview and the PDF never follow the personal choice, because they are shared with others.

### Overview

- Walking maps: `access`, reversed. Density and intersections: `amount`, with a mark at the benchmark in the legend, shown only when the project uses the published benchmark, as the text beside it already does. Vegetation, temperature and vulnerability: unchanged.
- **What is lost:** orange and blue no longer show at a glance which side of the density benchmark a square is on. The legend mark says where the line is.

### PDF report

- Each map names its scale. Population and intersection density: `amount`. Access maps and the access chart's bars: `access`. Walkability: `midpoint`. Green cover: `vegetation`. Temperature and vulnerability: `heat`.
- The colour bar stays continuous, with legacy's range, ticks, opacity and layout. The web app shows classes. Hue and direction match; exact shades can differ slightly within a class, and grid maps are printed at 70 % opacity as today.
- Green space access: squares with no access stay undrawn. Parks stay green on top, now solid with a 0.2 pt dark outline: some colour-blind readers cannot tell a flat park from the squares by colour alone (0.035 on Viridis, and the scale runs through green).
- The 25-city marks on the access chart and the target triangle on the colour bar get a white edge, because high values are now dark under them.
- Custom areas with no value are hatched instead of light grey `#c8c8c8`, which is nearly a colour of the midpoint scale (0.026 apart). No grey is safe from all five scales for colour-blind readers.
- The credit for the batlow scale leaves the references page, as the report no longer uses it.
- **This departs from legacy's colours on purpose.** Results, text and layout still follow legacy. A new decision record (ADR 0031) says so.
- The report's version goes from 1 to 2, so **every project's report shows as out of date until the next update**. Only the report step has to run again. Reports already downloaded keep the old colours, so old and new PDFs differ side by side.

## What is deleted

- `WALK_RAMP`, `BENCHMARK_RAMP`, `GREEN_RAMP`, `HEAT_RAMP`.
- `CHOROPLETH_RAMP` (a copy of Blues) and the preview colours only tests read.
- The web app's copies of the server's layer colours (`layerCatalog.ts`), and the study-area blue in `aoiColor.ts` and `templates/preview.py`.
- `batlow.json`, its lookup functions, the end-colour pairs, its credit and the unused message in every language, and the test comparing colours with legacy.
- The reader for the oldest format of saved map settings. Those users return to default layer colours.

## Checks

1. Every scale: five classes at least 0.07 apart and from both basemaps, in four kinds of vision; one-way scales get steadily darker for every class count from 3 to 9.
2. `midpoint`: both ends darker than the middle.
3. Walking maps have no grey: squares past the end of the search are the farthest class, at the scale's yellow end, as grey reads as no data. In the PDF: areas with no value are hatched, every mark has its white edge and every park its outline.
4. Every published metric and every raster layer resolves to a scale.
5. No indicator's code version differs from the main branch, so nothing recomputes.
6. The report's map and its Analysis metric resolve to the same scale, for all nine report maps. The Overview's maps likewise.
7. Before the pull request: the same city, on the Overview, on Analysis and in the PDF, side by side, in light and dark, for the owner to see.

## Risks

| Risk | Answer |
|---|---|
| The new colours look worse on a real city than as swatches | The owner sees real maps before the pull request; a colour change is one line in one file |
| Old and new PDFs are compared | Stated in the changelog and in ADR 0031 |
| The web build cannot find the file on the server | Existing tests cover files read from outside `svelte/`; the CI rule gains this file |

## Decisions for the owner

1. The PDF leaves legacy's colours (needed for coherence).
2. The density maps lose the orange and blue split, for a mark in the legend.
3. Everyone's palette choice on Analysis resets once, and maps there open with 5 classes instead of 7.
4. The five walkability score maps get fixed limits, so custom areas in one city can look alike.
