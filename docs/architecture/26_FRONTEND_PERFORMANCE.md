# Frontend performance and release qualification

Status: **normative** for new or materially changed frontend code.

This document defines how GHSCI measures the Svelte application. It complements
[`18_FRONTEND_ARCHITECTURE.md`](18_FRONTEND_ARCHITECTURE.md) and ADR
[`0009-svelte5-artifact-driven-frontend.md`](../adr/0009-svelte5-artifact-driven-frontend.md).

## Measurement classes

One number cannot represent an analytical web application. Qualification uses
four independent classes:

1. **Build weight:** recursive static imports for each SvelteKit route, measured
   as raw, gzip and Brotli bytes from Vite's client manifest.
2. **Network behaviour:** request count, transferred bytes, cancellation and
   cache reuse for a deterministic artifact state.
3. **Interaction behaviour:** INP, long tasks, metric-switch latency and map
   frame continuity in Chromium.
4. **Memory behaviour:** peak and retained JS heap across repeated large-result
   transitions, separated from MapLibre's native/WebGL allocations where the
   browser exposes them separately.

Build weight is deterministic enough for every change. Network, interaction and
memory use the frozen scenarios in `svelte/tests/e2e/deterministic`; they must not
be inferred from a production project that can change between runs.

## Bundle profiler

Run from `svelte/`:

```bash
npm run profile:bundle
node scripts/profile-bundle.mjs --json
```

The profiler reads SvelteKit's own build output.
`.svelte-kit/output/server/manifest-full.js` lists every route with the nodes
(layouts and page) it renders. Each node module exports `imports` and
`stylesheets`, which are the files SvelteKit preloads for it. A route's initial
graph is therefore exactly what SvelteKit loads for it: the application entry,
the ancestor layouts and the page. Other routes the router can load later are
excluded. Every route is measured, and no node numbers are kept in the script.
These files are SvelteKit internals, so a changed shape throws instead of
reporting zero. `--root <dir>` profiles another checkout's build, which is how
the gate measures the merge base.

For each feature-level dynamic import reachable from that graph, the profiler
also reports the incremental raw, gzip and Brotli bytes needed to activate it.
Files already in the route's initial graph are excluded. This makes an
activation boundary auditable: a higher deferred-entry count alone is not a
performance result.

Feature boundaries use the shared `DeferredComponent` host. It activates only
after client mount, forwards typed props, reserves feature-appropriate loading
space, contains import failures and supports an in-place retry. Domain imports
continue to target the public component name; the heavy implementation is an
internal `*Implementation.svelte` module. This keeps one loading/error contract
without a registry, a second router or hand-written Rollup chunk rules.

The committed baseline is
[`baselines/frontend-bundle-94c9bb8684c0.json`](baselines/frontend-bundle-94c9bb8684c0.json).
It was built with Node 22.18.0. Release comparisons must still build baseline and
candidate under the same Node major in one CI job; a stored report from another
machine is evidence, not a relative gate.
The companion
[`baselines/frontend-phase0-94c9bb8684c0.md`](baselines/frontend-phase0-94c9bb8684c0.md)
records the pre-fixture checks, warnings and structural observations.

Every deterministic Playwright result carries two pieces of evidence. The
journeys run on the production build, served the way nginx serves it.

- `browser-performance.json` records:
  - CLS, LCP and INP from `web-vitals`, with their attribution (the element
    behind the largest shift, the LCP element, the slowest interaction);
  - the Long Animation Frames, with the script behind each;
  - navigation timing, request count, DOM size and heap;
  - the commit and the fixture.
- `accessibility.json` is the paired automated WCAG evidence.

## Budgets

The bundle gate catches a heavy dependency reaching a page, and shows every
page's size on every pull request. It does not hold pages to fixed sizes, and it
never blocks a deploy.

On a pull request that touches `svelte/`, CI's frontend job profiles both the
change and its merge base (`HEAD^1`) on the same runner, and
`scripts/bundle-budget.mjs` fails the job when a route's initial graph grows by
more than `maxGrowthKiB` (15 KiB) Brotli in
[`svelte/scripts/bundle-budgets.json`](../../svelte/scripts/bundle-budgets.json).
An `approvals` entry (`route`, `maxGrowthKiB`, `reason`, `pr`) records reviewed
growth for one route. A route the base does not have is listed as new and not
failed. Every run prints each route's size, with its change over the base, to the
log and to the job summary. A push to `main`, and a pull request that leaves
`svelte/` alone, have no base build: the sizes are reported and nothing fails.

15 KiB is above what features, translations and dependency bumps add to a page,
and below what a misplaced heavy import does: MapLibre is about 200 KiB, the
schema-form editor about 85, a chart library 30-60. The two shell leaks found by
profiling on 2026-10-26 (8.0 and 10.9 KiB, below) are smaller than the limit;
they show in the summary's sizes, and profiling, not a gate, is what found them.

### Why there are no per-route budgets

From 2026-10-02 the gate also held Analysis to an absolute budget, and from
2026-10-26 every route to its own size plus 5%, lowered each quarter and never
raised (a ratchet). Absolute budgets were judged on the push to `main` too, so a
route over its budget stopped every deploy. They were removed on 2026-10-27:

- **They blocked work without changing it.** Analysis's cap was raised three
  times in eleven days, once while it was blocking every deploy for 90 B, and
  each time the decision was to keep the growth (the history below).
- **They were about to block everything at once.** A day after the per-route
  budgets were set, every route was within 3.5-4.7% of its budget, 6-8 KiB, and
  had grown about 1 KiB. Most of a route is the shared shell, so a dependency
  bump, a translation or a top-bar change grows all 28 routes together.
- **5% is not a cost a person notices.** About 8 KiB Brotli: tens of
  milliseconds on a slow mobile connection.
- The 5% relative gate they sat beside never needed an approval.

The first absolute budgets, set by the phase-0 programme, were targets rather
than gates until a surface met them, and only Analysis ever did:

| Surface | Phase-0 Brotli | First absolute budget |
|---|---:|---:|
| Home | 179.7 KiB | 125 KiB |
| Project overview | 170.3 KiB | 150 KiB |
| Analysis, current implementation | 477.7 KiB | 400 KiB when map-capable |
| Analysis without a map-capable artifact | not yet separable | 180 KiB, raised to 184 KiB, then 192 KiB, then 200 KiB |
| Data | 165.6 KiB | 140 KiB |
| Advanced configuration | 285.1 KiB | 170 KiB before editor activation |

Analysis's budget was raised from 180 KiB to 184 KiB on 2026-10-07. Feature work
had grown its initial graph to 184,410 B (180.1 KiB), 90 B over, which blocked
every deploy; the cap was raised by decision rather than the graph trimmed.
It was raised again, to 192 KiB, on 2026-10-10: the graph had reached 183.5 KiB,
half a KiB under the cap, so the next feature (the report download, #612) would
have blocked deploys the same way. Raised by decision
again, ahead of the breach this time.
It was raised to 200 KiB on 2026-10-13, for translation rather than features:
Paraglide compiles every language into each message function, so a Spanish
draft of any message the Analysis page shows (the Settings section names,
readiness, region labels, indicator families) adds to its graph. Translating
Settings took it from 188.1 KiB to 191.1 KiB. Loading one language at a time
was measured on 2026-10-18 and not built: Spanish costs 2.3 KiB on Analysis
(1.7 KiB on an average page), and Paraglide offers a single-page app no
client-side split, only one build per language with the server choosing it.
Worth revisiting when a third language ships.

On 2026-10-18 the graph stood at 199.4 KiB, grown by features. The toaster's
stylesheet left it instead of the cap rising: SvelteKit lists a dynamic import's
stylesheet among a route's preloads, so svelte-sonner's 14 KB of styles (2.4 KiB
Brotli) loaded on every route although the toaster itself is a deferred unit.
They are now injected when the toaster loads (`dynamicCompileOptions` in
`vite.config.ts`), and every route's initial graph is 2.2-2.4 KiB smaller
(Analysis 197.0 KiB). The region journey checks the toaster still positions.

On 2026-10-26 the shell was profiled at 184.1 KiB on Home, and two things it did
not need left it, before the per-route budgets were set:

- MapLibre's stylesheet (83 KB, 8.0 KiB Brotli) was imported by `app.css`, so
  every page loaded it, render-blocking, map or not. It now travels in the map
  chunk as a string (`map/maplibreStyles.ts`) and is written into the document
  when the first map module loads; the map's activation costs 8.5 KiB more. A
  plain CSS import would not do: SvelteKit would list it among the preloads of
  every route that can show a map. `map-load.spec.ts` checks the sign-in page has
  no MapLibre rule and a map still has its own.
- tailwind-variants' full build bundles a tailwind-merge of its own, beside the
  app's: 10.9 KiB Brotli on every page for three components. The app's `tv`
  (`#lib/utils.js`) is the lite build merged through `cn`, and
  `ui/variants.test.ts` holds every component, in every variant, to the classes
  the full build gives it. tailwind-variants is now 3.5 KiB in the shell.
  The Indicators and Open space settings keep the full build: the schema-form
  theme imports it.

Every route lost 15.7-15.9 KiB (Home 184.1 → 168.3 KiB, Analysis 197.0 → 181.1,
sign-in 168.8 → 153.1); Indicators and Open space settings lost 8.2. Left in the
shell, measured: Svelte 19.8 KiB, bits-ui and floating-ui 23.5 (the top bar's
menus), SvelteKit 12.5 and its devalue 4.0, TanStack Query 9.4, tailwind-merge 7.1,
the CSS 15.3, icons 4.4, the messages 3.3. The choropleth classifier
(simple-statistics, 1.5 KiB) rides in through the preferences store's defaults; it
is the next small cut.

### Activation-boundary result

The first boundary pass was measured before and after with Node 22.18.0 from the
same lockfile and working tree lineage. It changes delivery only; the complete
unit and deterministic product-journey suites are the result-parity gate.

| Surface | Before | After | Change |
|---|---:|---:|---:|
| Analysis initial graph | 490,856 B | 177,969 B | −63.7% |
| Advanced config before editor activation | 291,990 B | 180,377 B | −38.2% |
| Home/shared shell | 184,827 B | 177,439 B | −4.0% |
| Data | 169,631 B | 162,101 B | −4.4% |

The Analysis initial graph is now below the 180 KiB no-map target. Activating
the results map adds 253,869 B Brotli; opening the analysis rail adds 31,436 B;
opening workflow diagnostics adds 2,451 B. Activating the YAML editor adds
105,169 B. These are independently reported costs, not sums: separately
activated features can share already-loaded chunks. The advanced-config initial
graph remains 4.8% above its first target, so 170 KiB remains a target rather
than being weakened to match the implementation.

## Browser budgets

At the 75th percentile on the supported production device/network profile:

- LCP ≤ 2.5 s;
- INP ≤ 200 ms;
- CLS ≤ 0.1, which every deterministic journey is also held to;
- no metric-switch main-thread task > 50 ms;
- while an input layer of `GEOJSON_MAX_FEATURES` (15,000) loads, no script of the
  app's own over 50 ms, and the page never fetches or parses the layer itself;
  every deterministic run checks it (`map-load.spec.ts`). The main thread's
  remaining cost is MapLibre's, measured in
  [`18_FRONTEND_ARCHITECTURE.md`](18_FRONTEND_ARCHITECTURE.md#map-and-charts);
- an obsolete values request begins cancellation within 100 ms of a new choice;
- ten alternating metric switches do not produce monotonically retained heap;
- no metric transfers a whole-city value column;
- a metric switch never paints a blank frame.

The result transport enforces the first of the last two budgets structurally. The
values ride the grid's tiles, as an attribute named by the slug: the baked archive
when it carries the selected result set, the dynamic route's `?indicator=` otherwise
([ADR 0015](../adr/0015-grid-block-pyramid-and-indicator-tiles.md)). The browser
fetches only `format=summary` (at most 101 float values, plus exact counts) to class
them, then `format=classes` (a count and a population per class) for the legend, and
TanStack Query cancellation reaches both through `AbortSignal`.

The map enforces the second with two tile sources, a double buffer: a switch to new
tiles loads them into the idle source, drawn at opacity 0, and flips the two in the
same tick as the legend once every tile in view is in (or after 2.5 s). A switch
between two metrics the archive bakes is a paint change on the visible source.

Fixture dimensions and browser flags are part of the report. Results without the
fixture identity, commit, runtime and trial count are not comparable.

### Timing qualification

The durations above are judged by `svelte/tests/e2e/qualification`, run nightly by
`frontend-qualification.yml` on the self-hosted runner and on demand. Each run:

- uses a grid generated by `scripts/make_grid_pmtiles_fixture.py` with 100 m cells,
  50,176 cells, in one of two cases:
  - `baked`: every metric painted from the grid's archive;
  - `dynamic`: no metric in the archive, so every switch loads new tiles from the
    dynamic route (the fixture serves them from the archive's twin) and swaps;
- runs 5 trials in fresh browser contexts;
- makes 20 unmeasured warm-up switches per trial, then measures 10 alternating
  metric switches. The post-GC heap grows for about twenty switches and then levels
  off.

It fails:

- if long animation frames inside a switch window exceed zero at p75;
- if INP exceeds 200 ms at p75 of trials;
- if an abandoned values request takes more than 100 ms to abort, at p75. This is
  measured in the page, from the choice to the abort;
- if any trial retains more than 128 KiB more on every switch, or ends more than 10%
  above its first reading;
- if fewer than 5 trials complete.

Each case uploads a JSON report with the commit, grid, Chromium version, profile and
every trial.

The runner renders without a GPU on a shared server CPU, so it cannot judge budgets
meant for a user's device. Its first run (2026-10-04) measured INP p75 280 ms on the
baked grid and 288 ms on a 14,884-cell grid joined by feature-state, the path the
dynamic case replaced, which also had one blocking frame (~93 ms) per switch. Abort
latency (15 ms) and heap were within budget.

The nightly therefore runs with `GHSCI_QUALIFICATION_PROFILE=runner`:
- INP p75 ≤ 400 ms;
- at most one long animation frame per switch at p75.

These bounds sit above that run with margin, and still catch a regression of that size.
The device budgets above, INP ≤ 200 ms and no long frame, are the default. They apply to
a run on a machine with a GPU.

It is not a release gate: the runner's timings vary with the production load it shares.

## Server tile budget

A dynamic tile is a first read when the server's tile cache misses, and the map waits
for every tile in view before a metric switch commits. So the budget is on first reads,
at p95 per zoom, on a grid at the loader's 250,000-cell ceiling:

- native zooms (z ≥ `PYRAMID_NATIVE_Z`, 12): ≤ 150 ms;
- overview zooms (z < 12): ≤ 300 ms.

`bench/bench_grid_tiles.py` measures it on a synthetic grid around Rome, on both engines
(`BENCH_ENGINES`), and exits non-zero when a zoom misses. It runs by hand before a
change to tile SQL or the block pyramid; its timings depend on the machine, so it is not
a CI step. Measured 2026-10-13 on a loaded laptop: indicator tiles at most 204 ms
(overview) and 48 ms (native) on Postgres, 199 ms and 98 ms on DuckDB.

What keeps it in CI is the plan shape, which a regression changes before it changes a
timing:

- `tests/integration/test_postgres_tile_plans.py`: an overview indicator tile is a hash
  join, never a nested loop that probes a value per member, and repeated reads leave no
  generic prepared plan behind;
- `tests/contract/duckdb/test_indicator_tile_plan.py`: the DuckDB twin is a hash join,
  never a blockwise nested-loop join.

A read past `storage.pool.tile_statement_timeout_s` (15 s) is cancelled and answers
`503` with `Retry-After`, so a pathological tile costs a hole in the map, not a pool
connection.

Every first read ends in a write to the server's tile cache, and a full cache must not
make that write a pause for everyone else. The budget, at the cache's 1024-tile cap:

- a cache write: p95 ≤ 1 ms;
- event-loop lag during a burst of first reads: p99 ≤ 20 ms.

`bench/bench_tile_cache.py` measures both, against the cachelib file cache the SQLite
store replaced, and exits non-zero on a miss. It runs by hand, like the bench above.
Measured 2026-10-26 on the shared 4-core CI host, load average 5–125, writes paced at 50
a second: the store's writes at p95 0.29–0.72 ms with 16 and 64 KiB tiles and
0.95–1.9 ms with 220 KiB ones (Rome's mean; within budget only on the quieter runs),
reads under 0.1 ms, and loop lag p99 5.5–21 ms; cachelib's writes, made on the loop,
75–350 ms at p95, and loop lag p99 240–600 ms. In CI,
`tests/unit/api/test_tile_cache_off_loop.py` checks that no cache call runs on the loop
thread and holds the lag well under cachelib's, measured in the same test.

## Correctness gate

Performance never overrides analytical correctness. Result values, feature IDs,
null masks, quality flags, fixed-domain scales and published lineage must match
the frozen fixture. Data-derived breaks use the algorithm's declared tolerance.
An output that differs outside its contract does not receive a performance score.

## CI policy

- Required browser fixtures missing: **fail**, never skip.
- Unexpected skipped product test: **fail**.
- A product test that passes only on retry: **fail**. The one retry exists to
  record a trace.
- Any automated WCAG 2.2 A/AA violation: **fail**. Impact ranks remediation
  priority; it does not make a conformance failure optional.
- A page error, or a console error not on the journey's reasoned allow-list:
  **fail**.
- An API call the deterministic fixture does not answer: **fail**. The page would
  render it as an empty state, and the journey would pass without exercising it.
- A journey's CLS above 0.1: **fail**.
- A unit test that logs a console error or warning it did not declare with
  `expectConsoleOutput`, or declares one that never appears: **fail**.
- Any svelte-check or ESLint warning: **fail**.
- A pull request that grows a route's initial graph by more than 15 KiB Brotli
  over its merge base, without an approval: **fail**.
- Browser performance result without enough trials: inconclusive and **fail the
  qualification**, not necessarily the ordinary unit-test job.
- Stored reports are evidence; relative gates remeasure base and head on the same
  runner.
