# Indicator list in Analysis: design

Status: approved by the owner on 2026-12-29.
Mockups: `.superpowers/brainstorm/analysis-list/` in the main checkout (local only). The chosen look is layout C in
`index.html` with heading style 2 in `groups.html`.

## Why

The list on the left of Analysis is hard to scan:
- its first topic is 16 equal rows with nothing between them;
- the order looks random: it is alphabetical by the full name ("Access to any public transport"), while the row shows a
  shortened one ("Public transport");
- headings are fainter than the rows under them;
- names are cut where they differ ("Public transport every 20 minutes or…" and "…every 30 minutes or…");
- the topic buttons run off the side, and their topics are not the Overview's.

Goal: find an indicator by topic and group at a glance, with the same words and look as the Overview, in a list that
can take new topics and groups.

Not goals: new indicators, city figures in the rows, any change to the map or its legend.

## What the reader sees

**Topics fold.** Each topic is one line: an arrow, its name, and how many indicators it has. An open topic shows its
groups; a closed one that holds the indicator on the map shows that indicator's name instead of the count.

**Groups never fold.** Their headings are the Overview's: bold text on a light band.

| Topic | Group | Indicators, in order |
|---|---|---|
| **Access** | Food shops | Food market · Convenience store |
| | Public transport | Any stop · Every 20 minutes or better · Every 30 minutes or better |
| | Open space | Any size · Large · Large and green |
| | Eating out | Restaurant · Cafe · Fast food · Bar · Pub · Food court |
| **Walkability** | (none) | Walkability index · All daily needs nearby · Number of daily needs nearby |
| | Density | Neighbourhood population density · Dense enough for walking · Population density |
| | Streets | Neighbourhood street connectivity · Connected enough for walking |
| | Compared with 25 cities | the six indicators hidden by default, where a project shows them |
| **Vegetation** | (none) | Green cover · Vegetation index (NDVI) |
| **Heat** | (none) | Urban heat vulnerability · Heat vulnerability class · People most vulnerable to heat · Heat exposure · Heat sensitivity · Limited capacity to adapt · People with a heat index (hidden by default) |
| **City profile** | (none) | hidden by default, as today |

Rules:
1. An indicator, group or topic with nothing to show is absent, as today.
2. On arrival only the topic of the indicator on the map is open. After that the browser remembers which topics are
   open. Choosing an indicator elsewhere, or by a link, opens its topic.
3. Several topics can be open. Opening one moves only what is below it. An open topic's line stays at the top while
   its rows scroll.
4. Search looks in every topic, open or closed, by the short name, the full name, the description, the group and the
   topic. Matches show unfolded; clearing the search brings back what was open.
5. A row shows the short name. A long name wraps, never cut. The full name stays wherever a name stands alone: the map
   panel, the legend, the files.
6. The chosen row has the Overview's light tint, medium weight and the check. The dot for an out-of-date or failed
   indicator stays, and a closed topic that holds one shows the dot too.
7. The row of topic buttons goes: the topic lines do its job.
8. On touch screens every line is at least 44 px high.

**On the Overview**, two names follow:
- the heading "Daily needs" becomes "Food shops". It holds a food market and a convenience store, while the indicator
  "All daily needs nearby" also counts a public transport stop: one name for two things.
- "Green and heat" becomes two topics, **Vegetation** and **Heat**. Heat has one entry (land surface temperature)
  where a city has no heat vulnerability result; the owner's rule against one-item sections gives way here because heat
  is a subject of its own.

**Elsewhere**, the same topics and groups: the downloads, "Indicators shown in Analysis" in Settings, the list of what
a run will compute, the run details and the comparison. In those everything is open. The comparison
keeps City profile first.

## Approaches considered

**Layout.** One long list with headings (scrolls more than two and a half panel heights); one topic at a time in tabs
(a fourth topic no longer fits and needs a menu, which hides the others); **folding topics** (chosen by the owner: a
new topic is one more line).

**Headings of the groups.** A plain bold label, an icon, a column on the left, buttons on a line, folding groups;
**the Overview's bold text on a band** (chosen: the owner asked for the same style as the Overview).

**Name of the green topic.** "Green" is vague; "Green space" reads as parks, which are under Access; **"Vegetation"**
covers both of its indicators.

**Where the arrangement is kept.** Two ways:
- *In the web app only.* No project needs an update. But the comparison and the run details would keep the old topics,
  and "Daily living amenities nearby" would keep that name on the map while the list says "Number of daily needs
  nearby".
- ***With the indicators on the server*** (proposed). Topic, group, order and short name are declared once, in both
  languages, and every page reads them. Cost: these declarations are part of each result's identity, so the next
  run of a project computes its indicators again. No project shows as out of date: the status reads settings, not code
  (measured after the build; the design first said otherwise). On the Las Palmas test project that run took 12 seconds,
  downloaded nothing and changed no value; larger cities are not measured.

## What changes underneath

1. **`_metric_labels.py`**: `Topic` loses `DENSITY`; its three indicators move to Walkability. The headings become
   "Access", "Walkability", "City profile" (last), "Vegetation" and "Heat"; the stored keys of the topics stay. A new
   `Group` lists the groups in order. `MetricLabel` gains an optional `short_label` and `group`, and an order within
   the group. `ROLE_TOPICS` in `catalog/data_sources.py`, which says which topics a source feeds, follows.
2. **Two indicators move** from Access to Walkability: all daily needs nearby, and daily living amenities nearby, whose
   name becomes "Number of daily needs nearby".
3. **The metric catalogue** serves short name, group and group heading, already in display order and translated. The
   alphabetical sort goes. `make generate-api` follows.
4. **The web app**: `shortLabel`, which trims English names only, goes; so do the chips of the indicator list. The
   Overview reads its topic and group names from the catalogue instead of messages of its own. The band heading and the
   chosen-row tint become one shared piece used by the Overview and the list.
5. **Keyboard and screen readers.** Buttons that fold cannot sit inside the present list of options, so the list
   becomes plain buttons, as on the Overview: each topic says whether it is open, each indicator whether it is chosen.
   "/" still goes to the search; the up and down arrows still move through the rows.
6. The layers list keeps its look and its chips.
7. Texts in English and Spanish; the Spanish is a draft for review: Tiendas de alimentación, Transporte público,
   Espacios abiertos, Comer fuera, Densidad, Calles, Comparación con 25 ciudades, Vegetación, Calor.
8. `18_FRONTEND_ARCHITECTURE`, `08_INDICATOR_AUTHORING` (a new indicator names its group) and the changelog.

## How we know it works

- Every published metric has a topic and a place in the order, and every group is used: a test fails for a new
  indicator that forgets.
- List tests: only the chosen topic is open on arrival; a link opens its topic; the open topics are remembered; search
  finds an indicator in a closed topic and clearing it restores the folds; a closed topic shows the chosen name and the
  out-of-date dot; the keyboard reaches everything.
- Overview tests: four topics; the headings come from the catalogue.
- Looked at with the Las Palmas results at 390, 768 and 1280 px, light and dark, English and Spanish, and at 200 % text.
  The four Overview topics must fit on one line at each width.
