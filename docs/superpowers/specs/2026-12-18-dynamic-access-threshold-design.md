# Dynamic access threshold: design

Date: 2026-12-18. Follows PR #1016 (access measurement and views). Approved decisions are marked **(decided)**.

## Intent

The walking-distance threshold on the access maps should be something the reader moves, not a constant. Someone exploring a city should be able to ask "how many people live within 10 minutes of a bar?" and have the map and the city figure answer immediately, on every project.

Legacy GHSCI is not a separate mode. It is one setting of the same thing: a threshold of 500 m.

### What prompted it

On the Las Palmas reference run (`legacy_v4_16`), 497 populated squares were empty right beside squares at 400–600 m. The cause is legacy's 500 m walking limit: `destination_leg_cap_m=500` stops each destination's search 500 m out.

Elsewhere the 1,500 m search limit is too short for sparse categories. With it, 31 % of people have no value for bars, and 88 % for food courts.

On top of that, two things disagree in what they are read from. The square maps read one central point per square, while legacy scores each square from its sample points. Because of that mismatch (`metrics.mixed_support`), legacy-method projects show no exploration controls at all.

## Goals

1. **Search limit.** One project search limit, backed by research, under every method.
2. **Live threshold.** The reader can change the threshold from 100 m up to that limit while exploring. The map and the city % update immediately.
3. **Legacy is the 500 m case.** At its stored threshold, the published scorecard and downloads come out as before. On legacy projects, within the measured boundary effect below.
4. **One basis everywhere (decided).** A square is the average of its sample points, under every method. The map, the square figures and the city % are all read from the same sample points.
5. **Simplest system.** One stored measurement per category: the sample-point distance. One operation over it: the share within T, averaged per square, weighted by population for the city and the areas. Code that exists only for other bases is deleted.
6. **One control.** A compact threshold control (A′), separate from the legend, that works on phone and desktop and can be reused.
7. **A minimal legend.**

## Non-goals and anti-goals

- **Moving the threshold never changes the official figures.** Published figures use the threshold stored with each score (`threshold_m`, per slug, default 500). The owner's decision: exploring only.
- **The control does not show the official value.** No marker, no "official" label.
- **Out of scope:**
  - a different threshold per category on one map;
  - the neighbourhood density searches.
- **Anti-goal: a second path for exploration.** A view at the stored threshold must reproduce the stored figure.

## Stage 0: remove the `v1` methodology (decided)

No project uses it: 0 of 7 local projects (the deployed instance was not checked). It is the main source of the support mismatch. Delete it and every sign of it:
- **Policy and config:** the `"v1"` policy in `indicators/methodology.py`, the `Literal` entries in `methodology.py:51` and `settings/project_config.py:137`, and the frontend type (`stores/project/types.ts:36`).
- **Settings only v1 sets, with their non-default code paths:**
  - `connector_charging`;
  - `offset_unit_scaling`;
  - `max_snap_m`;
  - `component_min_nodes`;
  - `edge_intersection_truncation`;
  - `gtfs_coverage_gate`;
  - `all_origin_grid`;
  - `gtfs_interpolate_stop_times`;
  - `gtfs_extended_route_types`;
  - `gtfs_coverage_model`.

  Before deleting each one, grep it (per "unwired ≠ dead"). Keep a field if another method uses it with a non-default value.
- **Frontend:** the method picker entry and its label (`AggregationEditor.svelte`, message `aggregation_method_v1`), and the tooltip text about the v1 coverage gate (`map/tooltip.ts`).
- **Tests:** about 30 test files referencing v1. Delete the tests that only protect v1 behaviour.
- **Docs:** `docs/architecture/CONFIGURATION_REFERENCE.md` and `docs/architecture/specs/loaders/gtfs.md`. Loader spec parity applies.

## Evidence

### Cost: one search per category

Timed on the Las Palmas network (11,979 nodes) with the super-source search (`distances_from_snaps`):

| Search limit | 9 POI categories, one search each | One search over all POIs together |
|---|---|---|
| 1,500 m | 7 ms total | 1 ms |
| 5,000 m | 8 ms total | 2 ms |

- **An all-POI search can't do the job.** It only answers "nearest POI of any kind", so per-category display needs per-category searches anyway.
- **Run time is task overhead, not routing.** Each access task takes about 0.2–0.4 s, against 1 ms of routing.
- **The legacy leg-cap search grows with the cap.** It runs one bounded Dijkstra per seed (`_leg_capped_distances`), so its cost scales with the cap: roughly 16× at 2 km. The baseline is 0.12 s for 4,000 seeds on London at 500 m. Measure it at 2 km on Las Palmas and London before relying on it.

### Search limit: 2 km, adjustable to 3 km per project

| Source | Finding |
|---|---|
| Yang & Diez-Roux 2012, *AJPM* 43(1), US NHTS ([PMC3377942](https://pmc.ncbi.nlm.nih.gov/articles/PMC3377942)) | Median walk trip 0.5 mi (≈0.8 km); 97 % under 2 mi (3.2 km). From its fitted decay (β = 1.71/mi): 90th percentile ≈ 2.2 km, 95th ≈ 2.8 km. Derived, not reported in the paper. Meals 90th ≈ 1.5 km; recreation ≈ 3.2 km. |
| Boeing et al. 2022, *Lancet Global Health* ([arXiv 2205.05240](https://arxiv.org/abs/2205.05240)) | GHSCI scores at 500 m, 1,000 m neighbourhood, search limit 1,600 m. |
| CIHT, *Providing for Journeys on Foot*, Table 3.2 | Preferred maximum: 800 m town centre, 1,200 m elsewhere, 2,000 m commuting/school. |
| England NTS 2025 | Mean walk trip 0.7–0.8 mi; about 30 % of walks over a mile. |

- **2 km covers ordinary walking.** It is about the 90th percentile of walk trips and the UK everyday maximum, and it covers every standard threshold: 400, 500, 800 and 1,000 m, 1.2 km, and GHSCI's 1.6 km.
- **3 km is the cap.** Beyond 2 km it mainly adds recreation trips.
- **Unverified, not to be cited:** Merlin et al. 2021 and Millward et al. 2013.

### Legacy is the 500 m case: one search (decided)

Under `legacy_v4_16` the walking limit (`destination_leg_cap_m`) is raised to the search limit, and only one search is run.

- **Where the limit is checked.** Legacy rounds distances to whole metres at the end, but checks its limit on the exact walk.
- **The edge case.** A walk of 500.3 m is excluded under a 500 m limit. With a larger limit it is reached, rounded to 500, and passes "within 500 m".
- **Measured** on the reference run, 500 m vs 2 km, all 9 categories: 2 junctions out of 11,979 change their within-500 m answer (one for fresh food markets, one for pubs). Every other within-500 m distance is identical.
- **Decision.** Accept it. Only the sample points next to those junctions can move. The plan records the city-level difference on the reference run in the PR.

Removing the cap filled the empty squares: populated empty-beside-<700 m squares went from 343 to 7.

Legacy's own Las Palmas run matches the current reach shares exactly (convenience 66.9 % vs 66.9 %, public transport 93.3 % vs 93.3 %). So the cap was legacy's method, not a bug.

`scoring="soft_threshold"` is opt-in. Its sigmoid is non-zero past 500 m, so under a larger limit soft scores change by design. That is acceptable: soft scoring is not a legacy-parity mode.

## Approaches considered

1. **Sample-point distances plus a threshold view (chosen).** Each category's distance is stored once per sample point, out to the search limit. Every figure at T is the share of points within T: per square averaged, for the city and the areas weighted by population.
2. **One all-POI search, filtered in the browser.** Rejected: it cannot answer "nearest bar", and it saves nothing.
3. **Precomputed fixed thresholds as indicators.** Rejected: one slug per category × threshold, still no 600 m, and it contradicts "the threshold is a view".

## Design

### Measurement (backend)

- **Search limit.**
  - One project setting: default 2,000 m, range up to 3,000 m.
  - It replaces the 1,500 m defaults of `accessibility_distance_m` (`_params.py`, `_accessibility_config.py`).
  - Today it is a per-slug override (`indicators/config.py:75-160`). It becomes a project-level seed in the access settings, the way `scoring` and `slope` already are, and an explicit per-slug override still wins.
  - Under `legacy_v4_16`, `destination_leg_cap_m` takes this same value. The legacy leg-cap search model stays; only its bound moves.
- **Squares from sample points under every method (decided).**
  - `grid_access_from_sample_points` becomes the only behaviour: a square's score is the mean of its sample points' scores × 100, over squares that hold at least one sample point. Remove the field from `MethodologyPolicy` together with the representative-point grid path in `grid_accessibility.py`.
  - Squares with no sample point have no value, as in legacy.
  - The default method's published square figures change. Existing projects are recomputed (standing rule).
- **Delete `grid_distance_<key>_m`** (added in #1016): the per-square representative-point distance. With every method on sample points, nothing reads it.
- **Views read sample-point distances under every method.**
  - The city and area views score each sample point at T with `score_array`, average per square, then weight by population with the existing kernels.
  - With one basis everywhere, delete `views_available`, `VIEWS_UNAVAILABLE_*` and `metrics.mixed_support`.
  - The horizon a view reports is the search limit. Under the leg cap it is the cap's bound, not `parameters_json["accessibility_distance_m"]`, which that search ignores.
- **Invariant:** a view at the stored threshold reproduces the stored figure. The published-view test covers `legacy_v0` and `legacy_v4_16`.
- **Custom areas follow the slider**, on the same sample-point basis.

### Map paint (frontend)

- **Each square is coloured by its share of sample points within T** (0–100 %), from the server view. It recolours as the slider moves.
- **Squares with no sample point are empty.**
- **The fixed `m` distance scale goes** (`choropleth/fixedScales.ts`, `thresholdStops`). The square map is a 0–100 % share map.

### The control: A′, one-row slider (decided)

Approved on the mockup `threshold-compact-noicon.html`.

- **Placement:** one row about 40 px tall, at the top centre of the map; full width on a phone, under the top bar. Contents: `——●——  600 m 8 min | 26.5 %`.
- **No category label.** The category is selected in the list and named in the legend.
- **Slider:** from 100 m to the search limit. Dots mark 5, 10, 15, 20 and 25 minutes, and the thumb snaps to a dot when released within about 1 minute of it. Minutes are distance ÷ 80 m/min (4.8 km/h), for display only.
- **City %:** population-weighted, the live view figure, with a faint dotted underline.
  - Hover on desktop, or tap on a phone, opens one sentence: "**26.5 %** of residents live within **600 m** (about 8 min on foot) of the nearest bar, walking along streets."
  - A click pins it; a tap on the map closes it.
  - No icon, no official marker, no other text.
- **Starting value:** the stored `threshold_m` of the category's grid score. The value is per-project exploration state in localStorage and is never written to config.
- **Reuse:** a generic component, `MapRangeControl`, with value, unit formatter, snap stops, readout and explanation sentence supplied by the caller. It replaces `AccessExplore`'s threshold UI and Published/Explore switch, and the legend's `threshold` prop.

### Legend

- **Keeps:** a title ("People within 600 m of a bar"), a 0–100 % colour bar, and "no sample point" shown as empty.
- **Removed:**
  - the class table (cells and people per class);
  - the empty-squares line;
  - the reversed-scale note (already gone on `fix/access-card-quiet`).

## Tests (Tier 1–3 with the code)

- A view at the stored threshold equals the stored figure, under `legacy_v0` and `legacy_v4_16`.
- On the reference fixture, binary 500 m city figures with the leg cap at the search limit differ from cap 500 by no more than the measured boundary effect. Record the number.
- A square's value is the mean of its sample points' scores, under both methods.
- Component tests for `MapRangeControl`:
  - the thumb snaps to a dot;
  - the readout updates;
  - the explanation opens on hover (desktop) and on tap (phone).
- Stage 0: nothing references `v1` or the deleted fields. Loader spec parity passes.

## Open items for the builder

1. **The 7 squares still empty without the cap** (two clusters near (-15.45, 28.118) and (-15.414, 28.156)). Investigate them while building.
2. **Legacy leg-cap cost at 2 km and 3 km** on London. If it is slow, apply the existing chunking and threading. The semantics don't change.
3. **The built-in example's config.** If it pins 1,500 m or `v1` anywhere, move it to the new defaults (`reconcile_builtin_examples`).
4. **The deployed instance.** Confirm before the release that no project is on `v1`. Breaking projects is acceptable; they get recomputed.
