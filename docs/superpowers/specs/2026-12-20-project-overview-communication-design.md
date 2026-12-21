# Project main page as a city profile — design

Date: 2026-12-20. Status: draft for owner approval.
Reference mockup (throwaway, not in git): `.superpowers/brainstorm/60292-1797800225/content/overview-v10.html`,
maps rendered by `/private/tmp/claude-501/s/865694051217/scratchpad/render3.py`.

## Intent

The project main page (`/projects/{id}`, today's "Overview") becomes the city's profile: the
page an official opens to understand the city and passes on to colleagues and the public.
Analysis stays the analyst's tool. The page must make an impression through the map and clean
figures, never through hype: tone professional and scientific, wording in the style of the
GHSCI spatial report.

Readers: city officials and the public they share it with. The page stays behind sign-in
(no public page); sharing happens through the city card (PNG/PDF) and the full spatial
report (PDF).

## Goals

- One screen gives the city at a glance: a map, the city's name and facts, five headline
  figures.
- An address lookup shows walking times from any address in the study area.
- Four topics follow, in the order of the legacy spatial report, each with a map and its
  figures.
- Every figure is honest about what it measures; definitions are one click away.

## Non-goals

- No run controls, no progress bar, no settings on the page (the existing Overview rule
  stays: one current condition, one next action).
- Not every indicator: the full list lives in Analysis.
- No interactive analysis map (no layer switcher, threshold slider, pan-and-explore of
  results).
- No 25-city comparison on the page or the city card. **The full spatial report PDF keeps
  its 25-city pages** (owner's decision); the page labels it "Full spatial report (PDF)".
- No public link, no owner-written narrative summary (owner dropped it).

## Anti-goals (failure even if it works)

- Hype or claims the data cannot support (e.g. "dense enough to walk").
- Readings typed by us into headlines ("highest along the eastern coast"): the software
  reports, it does not interpret.
- A figure on the page that differs from the same figure in Analysis, the card or the report.
  (The card and the page show different selections of figures; each value is the same.)
- "No result" painted as if it were a measured long walk.
- A second copy of Analysis.

## Approaches considered

1. **City portrait** — map beside the city's name and headline figures; topics below.
2. **Scrolling report** — editorial chapters, each with its own map; calm, least impact.
3. **The map is the page** — full-screen map with theme cards; most striking, but it is
   Analysis again.

**Chosen: a hybrid** — the first screen of (1), the address card of (3), the chapters of (2).
Iterated through ten mockups and two adversarial reviews.

## The page, top to bottom

### 1. First screen

Left, the map (≈55 % width):
- **One fixed map**: "Longest walk to a daily need" — per street point, the longest of the
  three separate walks to the nearest fresh food market, convenience store and any public
  transport stop, in minutes on foot. Bands `<5, 5–10, 10–15, 15–20, 20–25, ≥25` min.
- Study-area boundary drawn. Squares whose street points have **no result** are shown in
  muted grey (see "Map rules").
- No pan or layer buttons. Legend bottom-right: title, one-line subtitle, bands, "No result
  within the 2 km search" (the project's own search limit), "Study area".
- Address search, top-left (see §2).

Right, the profile:
- Kicker `City profile · results of {date}`; the city name; link "Study area and data dates".
- Facts: residents (labelled *estimate*), study area km², residents per km².
- Heading **Share of residents**, then five rows, each icon · one-line label · value:

| Icon | Label | Slug |
|---|---|---|
| bus | 500 m walk to any transport stop | `pop_pct_access_500m_pt_any_score` |
| clock | 500 m walk to a stop with service ≤ 20 min | `pop_pct_access_500m_pt_gtfs_freq_20_score` |
| walker | Neighbourhood meets density benchmark | `pop_pct_nh_population_density_meets_threshold` |
| tree | 500 m walk to a large green space | `pop_pct_access_500m_large_public_green_space_score` |
| sun | Most heat-vulnerable areas | `pop_pct_urban_heat_guhvi_class_5_most_vulnerable` |

- Actions: **Share city card** (primary), **Full spatial report (PDF)**, **Open in Analysis →**.
  These are shares and a link, not run commands.

### 2. Address lookup

- A labelled search field; the reader types an address and presses Enter. No
  search-as-you-type: public Nominatim forbids it, and the existing geocoder throttles to
  1 request/s per process.
- Result: a pin and a card beside it. Card content:
  - address; "Nearest street point {d} m away";
  - one line: **{n} min** longest walk to a daily need;
  - group *Daily needs*: fresh food market, convenience store, any transport stop;
    group *Also nearby*: stop with service ≤ 20 min, public open space, large green space;
  - each row: line icon, name, a short bar (0–1.2 km scale, coloured with the map's band
    colour) with a dashed mark at **500 m**, and `{metres} m · {minutes} min`;
  - footnote: "Along streets, at 4.8 km/h. Address looked up with OpenStreetMap, not
    stored."
- An address outside the study area gets a plain message ("Outside the study area of
  {city}") and no figures. A row whose point has no result reads "No result within the
  2 km search", with that search's own limit.
- Minutes are `metres / 80` (4.8 km/h), rounded; "<1 min" below 1. 500 m ≈ 6¼ min, so the
  mark is placed by metres, never by minutes.

### 3. Four topics

Order and names from the legacy spatial report. Each topic: heading; one-line intro; a list of
figures (value · short label); one map with caption and legend; "Explore in Analysis →";
a closed **How this is measured** panel holding definitions, thresholds and sources.

1. **Walkability and destination access** — figures: density benchmark (88 %),
   connectivity benchmark (`pop_pct_nh_intersection_density_meets_threshold`, 98 %),
   fresh food market (`…fresh_food_market_score`), convenience store (`…convenience_score`).
   Map: walkability index relative to the city average, classes `<−3, −3 to −1.5, −1.5 to 0,
   0 to 1.5, 1.5 to 3, ≥3`. Panel: benchmarks (5,700 residents/km² and 100 intersections/km²
   within a 1 km walk; associated with walking for transport, Lancet Global Health 2022; not
   predictions); weighting; sources.
2. **Public transport access** — any stop (94 %), ≤ 20 min (75 %), ≤ 30 min
   (`…pt_gtfs_freq_30_score`). Map: walk to a stop with average service every 20 min or less.
   Panel: average scheduled interval, weekday timetable (GTFS), the project's time window.
3. **Public open space and green cover** — large green space (31 %), any public open space
   (`…public_open_space_any_score`), vegetation cover (`green_cover_pct`). Map: walk to a large
   green space (≥ 1 ha, NDVI ≥ 0.2 — the same indicator as the figure). Panel: definitions.
4. **Urban heat exposure and vulnerability** — most vulnerable (33 %, class 5 of 5), mean
   surface temperature May–August {year} (`pop_urban_heat_land_surface_temp_c`). Map: heat
   vulnerability classes 1–5 (`urban_heat_guhvi_class`), ranked within the city. Panel: index
   (Turner et al., 2025), Landsat 8 period, population weighting, "not air temperature".

Headline figures appear once as headlines; in the topics they appear again only with their
definition, next to the map they explain.

### 4. Footer

Run date; "Page, city card and full spatial report use the same analysis run"; the credits of
this project's data from the server's attribution registry (`GET …/attribution`): each name and
licence, linked, with the full credit lines in a closed panel. Nothing there while they cannot be
read.

## Map rules

- **Colour says:** minutes on foot to the nearest qualifying place, in fixed 5-minute bands
  (same bands on every walking map, the card's bars and the legends). The walkability map
  says position relative to this city's average; the heat map says vulnerability class.
- **Any transport stop = the nearer of an OpenStreetMap stop and a timetable stop**, as
  `sp_access_pt_any_score` does (element-wise max of the OSM and GTFS scores). Use it in the
  hero map, the card and the labels alike.
- **"No result" comes from the data, not from smoothing.** A point's missing distance
  carries a recorded reason (`no_destination_in_aoi` / `beyond_max_distance`,
  `accessibility.py:752,775`, written into row `lineage_json`). A grid square is marked when
  all its points lack a result; filling or smoothing never paints values into it.
- Clipped to the study area; study boundary drawn on every map.
- Colours from the app's tokens and a colour-blind-safe ramp; every map has alt text. No-result
  squares are drawn in a solid muted grey named in the legend *(plan's call: map tiles cannot
  carry a stripe pattern without new tile code)*.

## What has to be built (new)

1. **Daily-needs walk layer.** Served as an access view (virtual key `daily_needs`), computed
   at read time from the stored per-point distances: no new stored indicator *(plan's call;
   the design left "indicator vs view" to the builder)*.
2. **No-result squares.** Each access view also serves a median-distance raster and a
   no-result raster (squares whose points all lack a distance). The map and card need only
   *whether* a point has a result, which the per-point data already carries; the recorded
   reason is not shown, so it is not published *(plan's call)*.
3. **Address lookup endpoint** on the project: takes the typed address, geocodes it with the
   existing `NominatimGeocoder.search`, checks the point against the study-area polygon, finds
   the nearest sample point, and returns its distances, reasons and snap distance. Read-only.
   Address in the request body, not the URL, so it never lands in access logs.
4. **Deep links into Analysis.** Analysis accepts only `?panel=workflow` and `?autorun=1`; it
   needs a parameter that opens a given indicator (and threshold where relevant) for each
   topic's "Explore in Analysis".
5. **Static maps on the page.** Reuse the existing value-raster tiles
   (`/rasters/{key}/{z}/{x}/{y}.png`, TileJSON at `/rasters/{key}.json`) and the region
   geometry, in a MapLibre map with interaction off, fitted to the study area.
6. **Overview content swap.** Remove `CitySummary` (≈40 figures with 25-city median marks)
   from the page; the figures come from the existing `/city-summary` response by slug.
7. **City card** keeps its current six figures (convenience store, fresh food market, any public open space, stop with service ≤ 20 min, density benchmark, connectivity benchmark — owner's decision) and shows the same date as the page. Its values are the same stored indicators, so every figure it shares matches the page and Analysis.

## States and missing data

- The existing state machine stays (setup / checking / running / current / stale /
  incomplete / failed, `+page.svelte:262-334`). Only *current* and *stale* show the profile;
  *stale* adds a banner naming why (existing `REASONS`) and keeps the date visible.
- A figure whose indicator is not computed is left out; a topic with no figures is left out;
  a map whose layer is missing is replaced by a short note, never an empty frame.
- No timetable (GTFS): rows "≤ 20 min" and "≤ 30 min" disappear; "any stop" uses OpenStreetMap
  stops only and says so in its panel.
- No heat data: the heat topic and its headline row disappear.
- Phone width: first screen stacks (profile, then map, then address card as a full-width
  sheet); topics stack text above map.

## Constraints

- Theme: the app supports light and dark (`lib/stores/theme.svelte.ts`); use app tokens only,
  no hard-coded colours outside the map ramps.
- Overview rule (tests): no progress bar, exactly one `[data-role="next-action"]`. The address
  lookup is the page's only non-GET request; it is read-only, and the test asserting "zero
  non-GET" must be narrowed to allow exactly this one.
- Addresses: not stored, not logged. The geocoder's persistent cache (`get_cache("geocoding")`,
  keys `geocode_search:`) would store the query text — the lookup path must bypass it.
- Wording: the five headline labels and the topic figure labels as written above; definitions
  as in the mockup's panels. Tests with the code (Tier 1–3) per `15_TESTING.md`.

## Left to the builder

- Component split and file names; the request/response shape of the lookup endpoint; where the
  reason flag travels (parquet column vs separate read).
- The exact ramp colours, provided they are colour-blind-safe and readable in both themes.
- How the daily-needs layer is materialised (indicator vs view), within the slug rule.

## Answers to the builder check

Calls marked *(my call)* were settled by the design author, not the owner; check them.

- **Threshold.** The headline figures are the stored `pop_pct_access_500m_*` indicators,
  always at 500 m. The Analysis threshold control is a reader-side view and never changes
  them, so the page, card and report agree. Labels say "500 m" literally.
- **Which results.** Figures come from `/city-summary` (current succeeded result set per
  slug). A headline slug that is hidden or not computed for the project drops its row
  *(my call)*; the profile is never marked incomplete for it. Maps use the same result
  sets as the figures beside them.
- **Daily-needs layer.** "Any stop" distance = `min(sp_distance_pt_osm_any_m,
  sp_distance_pt_gtfs_any_m)` (OSM only when there is no GTFS). A point lacking any one of
  the three distances has no result for this layer. Grid square value = median of its
  points with a result *(my call)*; the address card reads the nearest point itself, so it
  may differ slightly from the square under the pin.
- **Walkability map.** `sp_walkability_index`: within-city z-score sum (0 = this city's
  average). No 25-city terms.
- **Address scope.** Inside = inside the unbuffered study area. Nearest sample point
  further than 200 m → "No street point near this address", no figures *(my call)*.
  Per-point data comes from the published snapshot parquet (`access_views.read_points`),
  not the project DuckDB, so it works during a run.
- **Lookup limits.** Reuse the geocoder's existing 1 request/s throttle and User-Agent;
  signed-in users only, same access check as the project's other routes. Whether the POST
  passes the idempotency middleware untouched is the builder's to check *(my call: make it
  pass without a key, as a read)*.
- **Stale.** The card and report export whatever results are current, with their date; the
  page's stale banner is the warning. No disabling.
- **Missing greenness.** Same rule as every figure: not computed → row and map drop out.
- **Languages.** All new text goes through the message catalogue with Spanish entries, like
  the existing home components.

### Definition panels (exact copy)

1. Density: 5,700+ residents per km² within a 1 km walk. Connectivity: 100+ intersections
   per km². Benchmarks associated with walking for transport (Lancet Global Health, 2022);
   not predictions. Shares weight 100 m grid squares by estimated residents. Sources:
   OpenStreetMap; population raster.
2. Average scheduled interval between departures, weekday timetable (GTFS), in the time
   window set for the project. Sources: GTFS; OpenStreetMap.
3. Large green space: public open space of 1 ha+ with vegetation index 0.2+. Vegetation
   cover: share of valid Sentinel-2 pixels with annual mean vegetation index 0.2+. Sources:
   OpenStreetMap; Copernicus Sentinel-2.
4. Heat vulnerability index (Turner et al., 2025): exposure, sensitivity, adaptive capacity;
   class 5 of 5. Surface temperature: Landsat 8, {heat window from the run}, averaged over
   grid squares weighted by residents. Not air temperature. Sources: Landsat 8, Sentinel,
   MODIS, WorldPop via Google Earth Engine.
