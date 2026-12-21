# Metric distribution widget — design

Date: 2026-12-21. Status: draft, waiting for the owner's approval. Revised the same day
after an independent review against the code and a trial on six real cities ("Evidence").

## Intent

A city average hides how people are spread around it. In a local Las Palmas run the
average resident's neighbourhood density is about 11,100 people per km², but residents
fall into two groups, around 9,000 and 15,000, and 88% live above the walking target of
5,700.

The Analysis page should show that spread for every metric it is true for, in the spot
where access metrics already show their walking-distance control.

## Goals

- One widget for all the metrics it applies to, chosen by a rule, with no metric names in
  the widget or on the page.
- The headline is readable without opening anything, and is the figure the app already
  publishes for the city.
- A new metric that fits the rule gets the widget with no extra work.

## Non-goals

- Dragging the target to see the share change. The structure leaves room for it.
- Distributions of custom areas, on the Overview, in Compare or in the report.
- Any change to the legend or to how access metrics work.

## Anti-goals

- A density-only widget, or one "if" per metric.
- A chart library: the bars are plain SVG.
- Any stored result, migration or recompute. Editing `src/ghsci/indicators/` or
  `src/ghsci/distributions.py` marks every project's results out of date, so the backend
  part stays in `src/ghsci/api/`.

## Which metrics

**The rule: the city figure is an average over residents, in the same unit as the map
squares.** Then the bars and the headline describe the same people. The catalog already
holds both facts, so nothing new is declared.

| Metric | Headline |
|---|---|
| Neighbourhood population density | share of people at 5,700 per km² or more |
| Neighbourhood street connectivity | share of people at 100 per km² or more |
| Walkability | city average |
| Daily living amenities nearby | city average |
| Urban heat vulnerability, Heat exposure, Heat sensitivity, Limited capacity to adapt | city average |

What the rule leaves out, and why that is right:

- **Access and yes/no metrics:** squares hold a score, the city figure is a share of
  people. Access has its own control; a yes/no has no spread to show.
- **Population density:** the city figure is people divided by area. In Rome that is
  2,165 per km², against about 22,700 for the average resident. Side by side they would
  read as an error.
- **Green cover and Vegetation greenness (NDVI):** the city figure is measured over land,
  not over residents.
- **Heat vulnerability class** and the comparisons with 25 cities: no city figure.

## What the reader sees

- **Closed:** the same rounded bar as the access control, top centre of the map: small
  bars in the map's colours, a target mark if there is one, and the headline.
- **Open** (hover, tap or keyboard on the headline): one plain sentence first, then the
  full chart with axis, target line and each bar's range and share. A note says that
  squares with no value are left out, as they are from the city figure.
- **Wording:** a target is "enough for walking", never "more is better". The study behind
  it found that the benefit levels off, and may reverse, at high density.
- **While loading:** the previous chart stays, dimmed. **If it fails:** no bar; the map
  and legend keep working.
- **Phone:** same position and width rules as the access control.
- **Screen readers:** the bars are also a table of ranges and shares.

## Approaches considered

- **A. Bars in the legend's table.** Smallest change, but each colour covers the same
  number of squares, so the two groups disappear.
- **B. Chart inside the legend.** Good link to the colours, but closed by default.
- **C. Strip under the map.** Easiest to read; costs a third of the map's height.
- **D. Widget in the access control's position.** Picked: the owner asked for this
  position, and the answer is always visible.

## Design

### Which metrics, and their target (backend)

Each grid item of the workspace response (`WorkspaceIndicatorDescriptor`,
`src/ghsci/api/workspace.py`) gains `distribution`: null when the rule does not hold, else

- `city_slug`: the metric's city figure;
- `target`: null, or `value` and `share_slug`. The value comes from the bundled 25-city
  reference file, where it already lives. The share is the stored "Dense enough" or
  "Connected enough for walking" figure.

If a project has turned that share off, the headline is the city average; the target mark
stays.

### Counting people (backend)

Reuse `GET …/indicator-results/{id}/values?format=classes` as it is. One change: the
maximum goes from 16 to 24 limits. The bars count people as the legend does.

### The headline (frontend)

Read from `GET …/city-summary`, which the page already calls for projects with custom
areas; it is now called for every project. Because the headline is the stored figure, it
always matches the Overview and the report.

### Choosing the bars (frontend, one pure function)

`distributionLimits(summary, fixedDomain, target)` returns the inner limits:

- equal steps of 1, 2, 2.5 or 5 times a power of ten: the smallest that needs at most 23
  limits, which gives about 13 to 24 bars;
- counted from the target when there is one, so the target is always a limit, and from
  zero otherwise;
- covering the 1st to 99th percentile of the squares, stretched to include the target.
  The first and last bars are open;
- the heat scores use 0 to 100, as their map does.

A bar takes the map colour at its middle; an open bar takes the colour at its limit.

### Components (frontend)

| Part | Job |
|---|---|
| `MapControlBar` | The rounded bar and its hover or tap details. Extracted from `MapRangeControl`. |
| `MapRangeControl` | The access slider, now inside `MapControlBar`. Same behaviour. |
| `DistributionChart` | Draws bars, target and axis from data, small or full size. Knows no metric. |
| `MetricDistribution` | Fetches the counts and city figures for the painted metric and fills the bar. |

The page shows the access control, the distribution, or nothing. The distribution shows
only when the painted metric has `distribution` and no custom-area measure is on the map.
`MetricDistribution` loads on demand, to stay inside the bundle budget. New text is in
English and Spanish (Spanish as draft).

## Evidence

Trial on six cities in local project databases, with the rules above:

| City | Density: people at target | Largest density bar | Connectivity: people at target |
|---|---|---|---|
| Las Palmas | 88.4% | 14% | 97.5% |
| Florence | 85.0% | 20% | 100.0% |
| Rome | 83.7% | 12% | 99.9% |
| Milan | 96.5% | 9% | 100.0% |
| Turin | 95.8% | 9% | 100.0% |
| London | 89.2% | 10% | 99.7% |

- The stored share leaves out people in squares with no value: checked on eight stored
  shares, from three Las Palmas runs and one other city. In the six cities above, 4 to 7%
  of residents live in such squares.
- Counting whole squares, as the bars do, instead of the part inside the city moves the
  share at the target by at most 0.15 points.
- The open end bars hold at most 7% of people for density, connectivity and walkability.
- Las Palmas' two density groups appear at all seven bar widths tried (475 to 1,900).
- Daily living is spiky: 43 to 81% of people sit at the maximum of 3.

Practice: histograms tied to a map are standard in CARTO (histogram widget), ArcGIS
(HistogramRangeSlider) and mapclassify (legendgram). One study of histogram legends found
that a background in statistics helped readers use them, hence headline and sentence
first. Targets: Cerin et al. 2022, Lancet Global Health.

## Tests

- **Rule:** the exact list of metrics that get the widget is asserted, so a catalog change
  that adds or drops one is noticed.
- **Headline:** equals the stored city figure, including when the share is turned off.
- **Agreement:** the bars from the target up add to the stored share within half a point,
  on a fixture with border squares and squares without a value.
- **Bars:** target on a limit, target outside the data, fixed scale, long tails, one
  repeated value, very few squares.
- **Access control:** existing tests pass unchanged after the extraction.
- **No recompute:** the shared indicator code hash is the same before and after.
- **Real project:** look at all eight metrics, light and dark, desktop and phone, before
  opening the pull request.

## Risks

- **Heat metrics are untested.** No local project checked has heat results. They need one
  real project with heat before the pull request.
- **Street connectivity says little:** 97 to 100% of people meet the target in all six
  cities. The chart is right, but rarely surprising.
- **Daily living may read poorly** as bars, because of its spikes. Decide on the real
  project.

## Calls I made, to confirm

1. Population density and the two green metrics do not get the widget.
2. The widget is always visible for its eight metrics, with no switch to turn it off.
