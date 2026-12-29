# Indicator List Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The indicator list in Analysis is found by topic and group at a glance, with the same words and look as the Overview, and can take new topics and groups.

**Architecture:** Topic, group, order and short name are declared once, with the indicators on the server; the metric catalogue serves them translated and already in display order. The web app only draws them: a new folding list in Analysis, bands under the topics in the downloads, Settings, the preview and the comparison, and an Overview that takes its topic and group names from the catalogue.

**Tech Stack:** Python 3 / Pydantic / FastAPI; SvelteKit with Svelte 5, Tailwind, Paraglide messages, vitest (browser mode), Playwright.

**Spec:** `docs/superpowers/specs/2026-12-29-indicator-list-design.md`. Mockups (local only, main checkout): `.superpowers/brainstorm/analysis-list/index.html` layout C, `groups.html` heading style 2.

## Global Constraints

- Work in `.claude/worktrees/overview-topics`, branch `feat/indicator-list`. Commit locally by file name, never `git add -A`; no push. No credit lines in commits. Never commit `CLAUDE.md`, `DESIGN.md`, `.superpowers/`.
- Python from `.venv` with `export PYTHONPATH=$PWD/src`. Web commands from `svelte/`. Never run vitest while a Vite build runs. Leave the servers on :5180 and :8000 alone.
- Run only the touched tests while working; everything once, in Task 6.
- Stored topic keys stay: `access`, `walkability`, `green_space`, `urban_heat`, `city_profile`. `density` goes.
- No formula, slug, metric key, map colour or class changes. No new indicators.
- Full names stay in the map panel, the legend and every file (CSV included). Only "Daily living amenities nearby" changes its full name, to "Number of daily needs nearby".
- An indicator, group or topic with nothing to show is absent; no placeholder text.
- Every line of the list is at least 44 px high on touch (`pointer-coarse:min-h-11`).
- Spanish texts are drafts: each new or changed key gets `"draft"` in the matching `es.review.json`.

## Decisions this plan takes

The design leaves these open; the owner can overrule any of them.

1. **On arrival** the list opens the remembered topics *and* the topic of the indicator on the map. So a topic closed over its chosen indicator is open again on the next visit. Topics opened this way are saved with the rest at the next fold. A row chosen elsewhere after arrival is scrolled into view; nothing scrolls on arrival, which would move where Tab starts.
2. **The open topics are remembered per browser, not per project**: the topics are the same in every city.
3. **Run details keep topics without groups.** They list calculation steps (distances, averages), and a step has no group of its own.
4. **Search matches words, not scattered letters**: every typed word must be part of the row's names, description, group or topic, without regard to case or accents. Enter maps the first row whose short name starts with the text, else the first match, and does nothing when the search is empty.
5. **Land surface temperature** has a whole-city figure only, so it is not in the Analysis list, but Settings, the comparison and the Overview show it: first in Heat.
6. **Short names of the 25-city group**, which the design does not list, are in the table of Task 1. They differ from every other name, so that no two ticks are called the same. The full name "Daily living amenities relative to 25 cities" is unchanged.
7. **The densities keep their colours.** Colours follow the topic, and Walkability's scale is another one, so `colours.json` names the three densities.

## Review Focus

1. A saved topic that no longer exists, or unreadable storage: the list opens normally. (Task 3)
2. The mapped indicator is hidden in this project or absent from it: no topic claims it, nothing breaks. (Task 3)
3. Search text with accents or capitals, and a search with no match: "Nothing matches", topics intact afterwards. (Task 3)
4. The indicator changes on the map while a search is typed: the search stays; its topic is open once cleared. (Task 3)
5. A name with no translation: English short name and group, in the same order. (Task 1)

## Files

| File | What it holds after |
|---|---|
| `src/ghsci/indicators/_metric_labels.py` | `Topic` (5), `Group` (7), `MetricLabel` with `short_label`, `group`, `order` |
| `src/ghsci/indicators/metrics.py` | catalogue in display order |
| `src/ghsci/api/vocabulary.py` | translated short names and groups; no sort of metrics |
| `svelte/src/lib/components/indicators/families.ts` | `metricGroups`, topic icons |
| `svelte/src/lib/components/indicators/listStyles.ts` (new) | `BAND`, `CHOSEN`: the look shared with the Overview |
| `svelte/src/lib/components/analysis/panels/IndicatorList.svelte` | the folding list |
| `svelte/src/lib/stores/openTopics.ts` (new) | which topics are open, in localStorage |
| `svelte/src/lib/components/ui/grouped-list/GroupedList.svelte` | the plain list only (layers, downloads), with bands |
| `svelte/src/lib/components/project/home/topics.ts` | four topics, named by the catalogue |
| `svelte/src/lib/components/analysis/indicatorGroups.ts` + test | deleted |

---

### Task 1: The server declares topic, group, order and short name

**Files:**
- Modify: `src/ghsci/indicators/_metric_labels.py`, `metrics.py`, `builtins/{composites,city_profile,_rollups,urban_heat,grid_accessibility,destinations,green_space,accessibility,custom_areas}.py`, `src/ghsci/catalog/data_sources.py`, `src/ghsci/api/vocabulary.py`, `src/ghsci/colours.json`, `src/ghsci/i18n/app/{es,es.review}.json`
- Regenerate: `openapi.json`, `svelte/src/lib/api/schema.d.ts` (`make generate-api`), `tests/fixtures/indicators/published_metrics.json`
- Test: `tests/unit/test_published_metrics.py`, `test_app_vocabulary.py`, `test_colours.py`, `test_all_daily_needs.py`, `test_data_sources.py`, `tests/e2e/test_catalog_endpoints.py`

**Interfaces — produces:**

```python
class Topic(StrEnum):   # member order is display order
    ACCESS = "access", "Access"
    WALKABILITY = "walkability", "Walkability"
    GREEN_SPACE = "green_space", "Vegetation"
    URBAN_HEAT = "urban_heat", "Heat"
    CITY_PROFILE = "city_profile", "City profile"

class Group(StrEnum):   # same shape as Topic; member order is display order
    FOOD_SHOPS = "food_shops", "Food shops"
    PUBLIC_TRANSPORT = "public_transport", "Public transport"
    OPEN_SPACE = "open_space", "Open space"
    EATING_OUT = "eating_out", "Eating out"
    DENSITY = "density", "Density"
    STREETS = "streets", "Streets"
    COMPARED = "compared", "Compared with 25 cities"

class MetricLabel:      # added fields
    short_label: str | None = None   # None: the label itself
    group: Group | None = None       # None: directly under the topic, before its groups
    order: int = 0                   # place within topic and group, from 1

class PublishedMetric:  # added fields, always served
    short_label: str
    group: str | None
    group_label: str | None
```

Sort key of `published_metrics()`: `(topic rank, group rank with None first, order)`. `order` is not served.

**The table** (key → full name if it changes; short name en / es; order). Groups in order, `—` = no short name.

| Topic, group | Metric key | Short en | Short es | # |
|---|---|---|---|---|
| Access, food_shops | `sp_access_fresh_food_market_score` | Food market | Mercado de alimentos | 1 |
| | `sp_access_convenience_score` | Convenience store | Tienda de barrio | 2 |
| public_transport | `sp_access_pt_any_score` | Any stop | Cualquier parada | 1 |
| | `sp_access_pt_gtfs_freq_20_score` | Every 20 minutes or better | Cada 20 minutos o menos | 2 |
| | `sp_access_pt_gtfs_freq_30_score` | Every 30 minutes or better | Cada 30 minutos o menos | 3 |
| open_space | `sp_access_public_open_space_any_score` | Any size | Cualquier tamaño | 1 |
| | `sp_access_public_open_space_large_score` | Large | Grande | 2 |
| | `sp_access_large_public_green_space_score` | Large and green | Grande y verde | 3 |
| eating_out | `sp_access_restaurant_score` | Restaurant | Restaurante | 1 |
| | `sp_access_cafe_score` | Cafe | Cafetería | 2 |
| | `sp_access_fast_food_score` | Fast food | Comida rápida | 3 |
| | `sp_access_bar_score` | Bar | Bar | 4 |
| | `sp_access_pub_score` | Pub | Pub | 5 |
| | `sp_access_food_court_score` | Food court | Zona de restauración | 6 |
| Walkability, none | `sp_walkability_index` | Walkability index | Índice de caminabilidad | 1 |
| | `sp_all_daily_needs` | — | — | 2 |
| | `sp_daily_living_score` → "Number of daily needs nearby" / "Número de servicios cotidianos cercanos" | — | — | 3 |
| density | `neighbourhood_population_density` | — | — | 1 |
| | `local_nh_population_density_meets_threshold` | — | — | 2 |
| | `population_density` | — | — | 3 |
| streets | `neighbourhood_intersection_density` | — | — | 1 |
| | `local_nh_intersection_density_meets_threshold` | — | — | 2 |
| compared | `all_cities_walkability` | Walkability compared | Caminabilidad comparada | 1 |
| | `all_cities_walkability_above_median` | Above the median | Por encima de la mediana | 2 |
| | `all_cities_walkability_below_median` | Below the median | Por debajo de la mediana | 3 |
| | `z_local_daily_living` | Daily living compared | Servicios cotidianos comparados | 4 |
| | `z_local_nh_population_density` | Population density compared | Densidad de población comparada | 5 |
| | `z_local_nh_intersection_density` | Street connectivity compared | Conectividad de las calles comparada | 6 |
| Vegetation | `green_cover_pct`, `green_index` | — | — | 1, 2 |
| Heat | `urban_heat_land_surface_temp_c`, `urban_heat_guhvi`, `urban_heat_guhvi_class`, `pct_urban_heat_guhvi_class_5_most_vulnerable`, `urban_heat_exposure_index`, `urban_heat_sensitivity_index`, `urban_heat_adaptive_capability_index`, `pct_urban_heat_guhvi_measured` | — | — | 1–8 |
| City profile | `region_population`, `region_area_sqkm`, `intersection_count`, `intersections_per_sqkm`, `sample_point_count` | — | — | 1–5 |

Topics es: Acceso, Caminabilidad, Vegetación, Calor, Perfil de la ciudad. Groups es: Tiendas de alimentación, Transporte público, Espacios abiertos, Comer fuera, Densidad, Calles, Comparación con 25 ciudades.

- [ ] **Step 1: Write the failing tests** in `test_published_metrics.py`

```python
def test_every_published_metric_has_its_own_place() -> None:
    """A new indicator that names no place, or another's, fails here."""
    places = [
        (owner.category, copy.group, copy.order)
        for owner in _publication_owners().values()   # ghsci.indicators.metrics
        for copy in [owner.publication]
    ]
    assert all(order >= 1 for *_, order in places)
    assert len(set(places)) == len(places)

def test_the_catalogue_is_in_display_order() -> None:
    by_topic: dict[str, list[tuple[str | None, str]]] = {}
    for m in published_metrics():
        by_topic.setdefault(m.topic, []).append((m.group, m.short_label))
    assert list(by_topic) == ["access", "walkability", "green_space", "urban_heat", "city_profile"]
    assert by_topic["access"][:5] == [
        ("food_shops", "Food market"),
        ("food_shops", "Convenience store"),
        ("public_transport", "Any stop"),
        ("public_transport", "Every 20 minutes or better"),
        ("public_transport", "Every 30 minutes or better"),
    ]
    assert by_topic["walkability"][:4] == [
        (None, "Walkability index"),
        (None, "All daily needs nearby"),
        (None, "Number of daily needs nearby"),
        ("density", "Neighbourhood population density"),
    ]

def test_every_group_is_used_in_one_topic() -> None:
    topics: dict[str, set[str]] = {}
    for m in published_metrics():
        if m.group:
            topics.setdefault(m.group, set()).add(m.topic)
    assert set(topics) == {g.value for g in Group}
    assert all(len(used) == 1 for used in topics.values())
```

In `test_app_vocabulary.py`: `test_the_catalogue_keeps_its_order_in_every_language` — `[m.key for m in localized_metrics(published_metrics(), "es")] == [m.key for m in published_metrics()]`; the Spanish food market has `short_label == "Mercado de alimentos"` and `group_label == "Tiendas de alimentación"`; with `_translating(monkeypatch, es={})` both read "Food market" and "Food shops".

In `test_colours.py`: `test_the_densities_keep_the_scale_of_amounts` — `scale_of_metric(key, "walkability") == "amount"` for the three density keys.

Also `test_no_two_metrics_share_a_short_name`: the short names of `published_metrics()` are all different, in English and in Spanish, and none is a topic heading.

- [ ] **Step 2: Run them.** `.venv/bin/python -m pytest tests/unit/test_published_metrics.py tests/unit/test_app_vocabulary.py tests/unit/test_colours.py -q`. Expected: the new tests fail (`Group` missing, "access" instead of "amount").

- [ ] **Step 3: `_metric_labels.py`**: the types above; docstrings of `Topic` and the module follow. Export `Group`.

- [ ] **Step 4: The declarations.** Fill `short_label`, `group`, `order` from the table in every `MetricLabel(`. `destinations.Access` gains `short_label: str | None = None`, `group: Group | None = None`, `order: int = 0`, which `_poi` accepts and `grid_accessibility._build_accessibility` passes on; the unpublished `pt_osm_any` and `pt_gtfs_any` name none. `Topic.DENSITY` → `Topic.WALKABILITY` everywhere, custom areas included. The eleven daily needs and daily living indicators, `Topic.ACCESS` → `Topic.WALKABILITY`: `sp_all_daily_needs`, `pct_all_daily_needs`, `pop_pct_all_daily_needs`, `sp_daily_living_score`, `local_daily_living`, `pop_daily_living`, `mean_daily_living`, and the custom-area `area_local_daily_living`, `area_pct_all_daily_needs`, `area_pop_daily_living`, `area_pop_pct_all_daily_needs` (`test_indicator_families.py` holds a family, and a rollup and its source, to one topic).

- [ ] **Step 5: `metrics.py`**: the new fields of `PublishedMetric` and the sort. `vocabulary.py`: `english()` gains `metric.<key>.short_label` where one is declared and `group.<key>` for each `Group`; `localized_metrics` translates both and no longer sorts. A metric without a short name takes the translated label. `_collation_key` stays (the POI categories use it).

- [ ] **Step 6: `data_sources.py`**: `ROLE_TOPICS` without `DENSITY`. Run `tests/unit/test_data_sources.py`; its derived set is the authority for what else moves (Access may leave a source that fed it only through daily needs).

- [ ] **Step 7: `colours.json`**: remove topic `density`; add to `metrics` `"neighbourhood_population_density"`, `"neighbourhood_intersection_density"`, `"population_density"`, each `{"scale": "amount"}`.

- [ ] **Step 8: Spanish** in `i18n/app/es.json` and `es.review.json`: the table, topics and groups; `topic.density` goes.

- [ ] **Step 9: Regenerate.** `make generate-api`. Rewrite `published_metrics.json` from `published_metrics()` and read its diff: only `short_label`, `group`, `group_label`, topic, topic heading, order of entries and the one new full name may differ.

- [ ] **Step 10: Follow the renames in the other tests**: `test_all_daily_needs.py:59` (topic `walkability`), `test_catalog_endpoints.py:92,183,225` ("Access", "Acceso"; the check that Spanish sorts differently becomes: the same order in both languages), `rollup_catalog_baseline.json` (rewrite with `.venv/bin/python tests/unit/test_rollup_catalog_snapshot.py`; only `category` may differ), and `grep -rn '"density"\|DENSITY' tests --include='*.py'` for topics.

- [ ] **Step 11: Run** `.venv/bin/python -m pytest tests/unit tests/decorator tests/e2e/test_catalog_endpoints.py -q` and `make lint type-check`. Expected: all pass.

- [ ] **Step 12: Commit** `feat(catalog)!: indicators name their group, place and short name`. (Correction after the build: no project goes out of date, since the status reads settings, not code.)

---

### Task 2: One grouping and one look for the web app

**Files:**
- Create: `svelte/src/lib/components/indicators/listStyles.ts`
- Modify: `svelte/src/lib/components/indicators/families.ts`, `analysis/indicatorModel.ts`, `ui/search-field/SearchField.svelte`, `ui/grouped-list/{GroupedList,GroupedListHarness}.svelte`, `layers/GroupedLayers.svelte`, `analysis/panels/GroupedDownloads.svelte`, `lib/test/topics.ts`
- Test: new `indicators/families.test.ts`; `GroupedList.svelte.test.ts`, `GroupedList.layout.svelte.test.ts`, `GroupedDownloads.svelte.test.ts`, `indicatorModel.test.ts`

**Interfaces**
- Consumes: `ProjectMetric.short_label`, `.group`, `.group_label` (Task 1).
- Produces:

```ts
// families.ts
export type Grouped = { topic: string; topicLabel: string; group: string | null; groupLabel: string | null };
export type MetricGroup<T> = { group: string | null; label: string | null; items: T[] };
export type MetricTopic<T> = { topic: string; label: string; groups: MetricGroup<T>[] };
/** The topics and groups of `items`, in the order given: the catalogue's. */
export function metricGroups<T>(items: readonly T[], of: (item: T) => Grouped): MetricTopic<T>[];

// indicatorModel.ts: PickableMetric gains shortLabel: string; group: string | null; groupLabel: string | null

// listStyles.ts
/** A group's heading, as on the Overview: bold text on a light band. */
export const BAND: string;    // 'bg-muted text-foreground flex min-h-[1.875rem] items-center text-[0.8125rem] font-semibold'
/** The row on the map. */
export const CHOSEN: string;  // 'bg-sky-50 font-medium hover:bg-sky-50 dark:bg-sky-950/60'

// lib/search.ts
/** Whether every word of `asked` is part of `texts`, without regard to case or accents. */
export function matchesWords(asked: string, texts: readonly (string | null | undefined)[]): boolean;

// SearchField: `slash?: boolean` — "/" anywhere outside a text field focuses it while it is visible, and it shows the "/" hint
// GroupedList: `band?: (item: T) => string | null` — a heading over each run of items with the same one
```

- [ ] **Step 1: Failing tests.**
  - `families.test.ts`: `metricGroups` keeps the order given; items without a group come as one group with `label: null`; no topic or group is empty.
  - `lib/search.test.ts`: "bar" does not match "Any stop" with its summary; "poblacion" matches "Densidad de población"; "food fresh" matches "Access to a fresh food market"; "zzz" matches nothing; an empty text matches everything.
  - `GroupedList.svelte.test.ts`: `test('a band names each run of rows')` — two bands, each a list named by its band (`getByRole('list', { name: 'Food shops' })`), and a search that empties a band removes it. Delete the listbox tests ("Enter chooses the highlighted row", both `aria-checked` ones); the footer test looks for the list instead of the listbox; the others lose `as`.
  - `GroupedDownloads.svelte.test.ts`: rows read "Food market" under the band "Food shops", their tick's accessible name is the short name, and a search for "fresh food" still finds it by the full name.
- [ ] **Step 2: Run** `npx vitest run src/lib/components/indicators src/lib/components/ui/grouped-list src/lib/components/analysis/panels/GroupedDownloads.svelte.test.ts`. Expected: the new tests fail.
- [ ] **Step 3: Implement** the interfaces. `GroupedList` loses the `as` prop, the listbox branch, `onSelect`, `checked`, `ListGroup.chip` and its own "/" handler (now `SearchField slash`). It searches with `matchesWords`. Its chips stay, for the layers and the downloads. `GroupedDownloads` builds its topics with `metricGroups` and passes `band`; its `keywords` are short name, full name, summary, group. A row's tick is named by what it shows, so that voice control matches; its `title` is the full name. Names wrap instead of being cut. `TOPIC_ICONS`: `green_space: Leaf`, `urban_heat: Thermometer`, no `density`.
- [ ] **Step 4: `lib/test/topics.ts`** follows the five headings. `IndicatorList` does not compile until Task 3 rewrites it, so `npm run check` waits for the end of Task 3.
- [ ] **Step 5: Run Step 2's command.** Expected: pass.

No commit yet: Tasks 2 and 3 land together, since the listbox leaves `GroupedList` here and its last user changes there.

---

### Task 3: The folding list in Analysis

**Files:**
- Create: `svelte/src/lib/stores/openTopics.ts`
- Rewrite: `svelte/src/lib/components/analysis/panels/IndicatorList.svelte` and its test
- Modify: `analysis/panels/IndicatorsPanel.svelte` and test, `analysis/indicatorModel.ts` and test, `lib/analysis/workspace.ts` (type of `upcomingTopics`), `stores/resetAll.ts`, `svelte/messages/{en,es,es.review}.json`
- Delete: `analysis/indicatorGroups.ts`, `indicatorGroups.test.ts`; message `indicator_topic_access_short`
- Test: also `svelte/tests/e2e/analysis-workspace.spec.ts`, `deterministic/{artifact-states,view-changes}.spec.ts`, `deterministic/artifact-fixtures.ts`, `qualification/switching.spec.ts`

**Interfaces**
- Consumes: `metricGroups`, `BAND`, `CHOSEN`, `SearchField slash` (Task 2), `matchesWords`.
- Produces:

```ts
// openTopics.ts, key 'ghsci_open_topics_v1', added to PERSISTED_KEYS
export const loadOpenTopics: () => string[];              // [] when none is saved or it is not a list of texts
export const saveOpenTopics: (topics: readonly string[]) => void;
// IndicatorList props unchanged: { workspace, marks, muted }
// upcomingTopics(...) returns MetricTopic<ProjectMetric>[] ; metricsByTopic goes
```

**Behaviour**
- `open` starts as the saved topics. The list remembers the last key it opened a topic for; when `workspace.selectedFamilyKey` is another one, found in the list, its topic joins `open`. New `metrics` with the same selection open nothing. Only the reader's own folding is saved (the whole open set, at each toggle).
- Topic line: a `<button aria-expanded aria-controls>` inside an `<h2>` (the page's `<h1>` is the level above): chevron (turned when open), name, then the count, or the chosen indicator's short name when closed over it, and also the dot when a closed topic holds an out-of-date or failed indicator (failed wins). `sticky top-0` within its section, `bg-card`, font weight above the band's rows.
- Under it, for each group: the band (`<h3 class={BAND}>`), then `<ul aria-labelledby>` of rows. A group without a heading is named by its topic. A row is `<button aria-pressed>` with the short name, `title` = summary, the dot, and the check and `CHOSEN` when mapped.
- While the search has text, every topic with a match is shown open and its line is a plain heading; matching is `matchesWords(asked, [shortLabel, label, summary, groupLabel, topicLabel])`. No match: `m.grouped_list_empty`.
- Keys: "/" focuses the search; Enter there follows Decision 4; ArrowDown there goes to the first line; ArrowUp and ArrowDown move between the visible topic lines and rows, and up from the first returns to the search. Tab keeps working through them all.
- Scrolling: the search stays fixed and the list below it is its own scroller, without padding above, with `scroll-padding-top` of a topic line. `AnalysisSidePanel`'s padded scroller at line 61 becomes a full-height column for this view; the preview keeps its padding.
- `muted`: rows greyed, nothing marked as chosen, as today.
- The list is `role="group"` named `m.indicator_list_label()`; its search is named `m.indicator_list_search()`.

- [ ] **Step 1: Failing tests** in `IndicatorList.svelte.test.ts` (catalogue: food market and convenience store in Access/Food shops, walkability index in Walkability, population density in Walkability/Density). `localStorage.clear()` before each.

```ts
test('on arrival only the topic of the mapped indicator is open', …)
  // workspace('walk'): button Walkability aria-expanded=true, Access aria-expanded=false; "Food market" absent
test('a closed topic says how many it holds, or the chosen one', …)
  // Access: "2"; after closing Walkability its line reads "Walkability index" and not "2"
test('open topics are remembered', …)
  // open Access, unmount, render again: Access and Walkability expanded
test('a saved topic that is gone, or unreadable storage, changes nothing', …)
  // localStorage 'ghsci_open_topics_v1' = '["density"]', then '{', then '{"a":1}'
test('choosing elsewhere opens its topic', …)
  // rerender with selectedFamilyKey 'food'
test('a mapped indicator that is not listed opens nothing', …)
test('search looks in closed topics, by short name, full name, group and topic', …)
  // 'fresh', 'food shops', 'ACCESS' each show "Food market"; clearing: Access closed again
test('no match says so, and the topics come back', …)
test('a change of indicator keeps the search and opens its topic once cleared', …)
test('Enter maps the row that starts with the text, before one that holds it', …)  // 'pub' → pub, not public transport
test('Enter in an empty search does nothing', …)
test('a topic closed by the reader stays closed when the results are read again', …)  // new metrics array, same key
test('a closed topic that is chosen and out of date shows its name and its dot', …)
test('arrows move between the visible lines', …)
test('a closed topic shows the dot of a row in it; failed before out of date', …)
test('the chosen row is pressed and has a check; muted shows neither', …)
test('a group heading names its rows', …)                 // getByRole('list', { name: 'Food shops' })
```

  A layout test with real styles: a sticky topic line sits at the top edge of the scroller, and a row reached with ArrowUp is not under it.

  In `IndicatorsPanel.svelte.test.ts`: the preview shows topics, bands and short names, with no button and no search.

- [ ] **Step 2: Run** `npx vitest run src/lib/components/analysis src/lib/stores 'src/routes/projects/[project_id]/analysis'`. Expected: the new tests fail; `resetAll.svelte.test.ts:118` pins the key list and gets the new key.
- [ ] **Step 3: Implement** the store, the list and the preview. The preview uses the same topic line look, the band and plain rows, everything open.
- [ ] **Step 4: Delete** `indicatorGroups.*`, `metricsByTopic` and the message. `grep -rn "shortLabel(\|indicatorGroups\|metricsByTopic\|indicator_topic_access_short" svelte/src svelte/tests` finds nothing.
- [ ] **Step 5: `analysis-page.svelte.test.ts`** has dozens of `option` lookups in this list, the helper `mapped()` (reads `aria-checked`), and density topics. Give it one helper that opens the closed topics and returns a row by exact name, and move every lookup to it.
- [ ] **Step 5b: Browser tests** ask for `button` where they asked for `option` *in this list* (other pickers keep theirs):
  - `artifact-states.spec.ts:47` counts `button[aria-pressed]`; `:353` and `:800` click the button, opening its topic first where it is not the mapped one's; `ROW_LABEL` becomes the fixture's short names; `:412` fills `getByRole('searchbox', { name: 'Search indicators' })`; `:816` and `:820` use the searchbox too; `:949` waits for `getByRole('button', { pressed: true })`.
  - `view-changes.spec.ts:75,90`, `analysis-workspace.spec.ts:151-159` (`aria-pressed`; the legend shows the full name, so read it from the page the row opens, not from the row) and `switching.spec.ts:80` (take the short name from its own table).
  - `touch-targets.spec.ts`: one test of the topic lines and rows with `ARTIFACT_SCENARIOS.current`.
  - `artifact-fixtures.ts`: `short_label`, `group`, `group_label`, the new headings, no `density`.
- [ ] **Step 6: Run** Step 2's command, `npm run check`, `npm run lint`, then `npx playwright test artifact-states view-changes touch-targets forced-colors`. Expected: pass.
- [ ] **Step 7: Commit** Tasks 2 and 3: `feat(analysis): indicator list in folding topics and named groups`.

---

### Task 4: The same groups in Settings and the comparison

**Files:**
- Modify: `svelte/src/lib/components/indicators/ShownIndicators.svelte`, `compare/{compare,snapshotChange}.ts`, `project/SnapshotComparison.svelte`, `routes/compare/+page.svelte`, `routes/projects/[project_id]/data/+page.svelte`, `messages/{en,es,es.review}.json`
- Test: `settings/indicators/indicators-page.svelte.test.ts`, `compare/{compare,snapshotChange}.test.ts`, `routes/compare/page.svelte.test.ts`, `SnapshotComparison.svelte.test.ts`, `data-page.svelte.test.ts`, `settings/settings-pseudo-locale.svelte.test.ts` (its metric needs the new fields)

**Interfaces**
- Consumes: `metricGroups`, `BAND`.
- Produces: `TopicSection<Row> = { topic; label; rows: Row[] }` keeps its shape; `CompareRow` and `ChangeRow` gain `shortLabel: string` and `group: string | null` (the heading). The CSVs keep `label`, the full name.

- [ ] **Step 1: Failing tests.**
  - Settings: under "Access", the band "Food shops" over the ticks "Food market" and "Convenience store"; searching "fresh food" finds "Food market"; searching "eating out" finds its six; a topic's own tick still shows or hides all of it.
  - `compare.test.ts`: City profile first, then Access, Walkability, Vegetation, Heat; the rows of a topic without a group come first; `compareCsv` writes "Access to a fresh food market".
  - Compare page and `SnapshotComparison`: a band row "Food shops" before "Food market".
- [ ] **Step 2: Run** these test files. Expected: the new assertions fail.
- [ ] **Step 3: Implement.** Settings searches with `matchesWords`; one `<ul class="sm:columns-2">` per group, named by its band. Tables: a `<tr>` with `<th scope="colgroup" colspan>` in the band's look where `group` changes and is not null. Data page: drop `density` and its message; `data_topic_green_space` = "vegetation" / "vegetación", `data_topic_urban_heat` = "heat" / "calor".
- [ ] **Step 4: Run** Step 2's files, `npm run check`, `npm run lint`. Expected: pass.
- [ ] **Step 5: Commit** `feat(web): the same indicator groups in Settings and the comparison`.

---

### Task 5: The Overview takes its topics from the catalogue

**Files:**
- Modify: `svelte/src/lib/components/project/home/{topics.ts,CityProfile.svelte}`, `messages/{en,es,es.review}.json`
- Test: `topics.test.ts`, `CityProfile.svelte.test.ts`, `project-home.svelte.test.ts`, `ProfileMap.svelte.test.ts`, `routes/projects/[project_id]/overview-page.svelte.test.ts` (924 and 959 click "Green and heat"), `svelte/tests/e2e/deterministic/artifact-fixtures.ts` (a `region` grain `pop_pct_access_500m_pt_any_score`), `tests/unit/test_published_metrics.py:343`

**Interfaces**
- Consumes: `topic_label`, `group_label` of `ProjectMetric`; `topicIcon`, `BAND`, `CHOSEN`.
- Produces: `TOPICS: readonly { topic: string; headings?: true; rows: Row[] }[]` with topics `access` (headings), `walkability`, `green_space` (VEGETATION, NDVI), `urban_heat` (TEMPERATURE, HEAT). `TopicView.id` is the topic key, `title` the `topic_label` of its first measure's metric, `icon` `topicIcon(topic)`. `Measure.heading` is the metric's `group_label` where the topic has headings. `Row.heading`, `under()`, `title` and `icon` of `TOPICS` go. A row whose slug no metric publishes is absent.

- [ ] **Step 0:** `lib/test/topics.ts` gains `metricsOf(slugs)`: published metrics with topic, group and region grain for the Overview's slugs. The Overview tests that pass empty or topicless metrics use it.
- [ ] **Step 1: Failing tests.** `topics.test.ts`: titles are "Access", "Walkability", "Vegetation", "Heat"; Access's headings are "Food shops", "Public transport", "Open space", "Eating out"; the other three have none (Walkability's groups would each head one row); headings and titles come from the metrics given (change `group_label` in the input, the heading follows); without a heat vulnerability result Heat holds only the temperature, and without either it is absent. `CityProfile.svelte.test.ts`: four topic buttons.
- [ ] **Step 2: Run** `npx vitest run src/lib/components/project/home 'src/routes/projects/[project_id]/overview-page.svelte.test.ts'`. Expected: the new assertions fail.
- [ ] **Step 3: Implement.** `CityProfile` takes `BAND` and `CHOSEN` instead of its own classes; its sticky rule and paddings stay. The row of topics may wrap onto a second line instead of running off the card at large text. `topics.test.ts:340-342` compares the density scales by key with topic `walkability`. Delete the messages `topic_access`, `topic_walkability`, `topic_green_heat`, `measure_heading_{needs,transport,open_space,eating}` after a grep finds no other use.
- [ ] **Step 4: Run** Step 2's command, `.venv/bin/python -m pytest tests/unit/test_published_metrics.py -q`, `npm run check`, `npm run lint`. Expected: pass; the counts 12, 20 and 8 stand.
- [ ] **Step 5: Commit** `feat(overview): vegetation and heat are topics of their own, named by the catalogue`.

---

### Task 6: Documents, the whole suite, and a look at a real city

**Files:** `docs/architecture/08_INDICATOR_AUTHORING.md` (topics at line 78, `MetricPublication` → `MetricLabel` with its new fields, "a new indicator names its group and place"), `docs/architecture/18_FRONTEND_ARCHITECTURE.md` (line 56: four topics; line 308: the picker; the list's folding and where its order comes from), `docs/architecture/11_INDICATOR_CATALOG.md` (lines 37-40), `CHANGELOG.md`, and the tour text `tour_indicator_body`, which says "by family", in both languages.

- [ ] **Step 1: Documents.** Under "Unreleased", first:

> - **The indicator list in Analysis folds by topic** and names its groups: Food shops, Public transport, Open space, Eating out, Density, Streets. Names are short and no longer cut; the search also finds groups and topics. The browser remembers which topics are open. The downloads, Settings, the comparison and the preview of a run show the same groups.
> - Topics are now Access, Walkability, Vegetation, Heat and City profile; density and street connectivity are part of Walkability. On the Overview, Vegetation and Heat are two topics, and the heading "Daily needs" is "Food shops". "Daily living amenities nearby" is now "Number of daily needs nearby".
> - No project needs an update for this: the new names show at once. The next run of a project computes its indicators again, because their code changed; no method changed and no data is downloaded again.

  The line above it in the file that says the Overview has three topics is about the same unreleased build: change it to say four.

- [ ] **Step 2: Whole suites**, the two languages side by side: `make test-fast test-integration lint type-check`; in `svelte/`, `npm run check && npm run lint && npm test`, then (never together with vitest) `npx playwright test`. Expected: all pass. A failure that main also has is reported by name.
- [ ] **Step 3: Las Palmas.** On the scratch copy of the test city, with an API and web app on free ports: run the update; confirm that it downloads nothing and that every published value equals the one before it. Note how long it takes.
- [ ] **Step 4: Look** at Analysis, the Overview, Settings › Indicators and the downloads at 390, 768 and 1280 px, light and dark, English and Spanish, and at 200 % text. The four Overview topics fit on one line at each width; no name is cut; nothing scrolls sideways; lines are 44 px on touch. With the keyboard alone: "/", type, Enter, arrows, fold.
- [ ] **Step 5: Commit** `docs: indicator topics and groups`. Report what was not checked. No push and no pull request without the owner's word.
