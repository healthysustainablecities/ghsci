# Results values transport at metro scale — measurements and bound

**Date** 2026-08-17 · **Machine** M4 Max, Chrome/Chromium (Playwright headed, real GPU)
· **Dataset** project `33c17e27-931a-4bc4-accc-7dc16b529c9c` (Rome): 268,270
grid-cell result rows, 203,442 after reporting-scope filtering.

The Results choropleth joins indicator values onto immutable vector tiles
client-side via MapLibre feature-state. Both halves of that join were unbounded
per metric switch: the `/values` JSON payload resent a uuid→value map for every
feature, and `syncFeatureValues` walked one `setFeatureState` per feature plus a
per-id removal diff. This report measures both at Rome scale, and the bound that
was implemented.

## Measured: the old path (JSON + per-id diff)

Server, per metric switch (route stages, DB copy, warm OS cache):

| stage | cost |
|---|---|
| `list_values_for_set` (SQL + FeatureId dict) | 262 ms |
| reporting scope closure (memoized per generation after 1st) | 233 ms |
| scope filter dict | 80 ms |
| pydantic construct + `model_dump` | 95 ms |
| `canonical_blob` (sorted-key JSON) | 137 ms |
| gzip level 5 | 217 ms |
| **total server CPU** | **~1.0 s** |

Wire: **10.49 MB raw / 5.58 MB gzipped** — ~55 B/feature, most of it 36-char
uuid keys resent on every switch (uuids are random: near-incompressible).

Client (headed Chromium, real Rome tiles):

| stage | cost |
|---|---|
| `JSON.parse` 10.5 MB | 32 ms |
| finite-filter Record copy | 36–68 ms |
| `syncFeatureValues` loop (203k sets) | 60–84 ms |
| per-id removal diff (switch to sparser metric) | ~half the 375 ms pane-measured loop |
| **settle to idle after apply** | **1.7 s** (old-policy tiles), sometimes as ONE 1.8 s main-thread stall |
| zoom with state resident | 2.1 s wall, 1.7 s stall |

## Where the settle time actually goes

CPU profile of two warm switches (2.3 s idle-wall total):
`updatePaintArrays` ≈ 1.5 s, `Tile.setFeatureState` ≈ 0.5 s,
`coalesceChanges` ≈ 0.13 s. MapLibre rebuilds **per-vertex paint buffers for
every cached tile's buckets** (× 2 layers: fill + outline) whenever any of the
source layer's state changes. Three consequences, all verified:

- **Chunking the writes is strictly worse.** Each slice-frame re-applies the
  full accumulated state to every cached tile: 6 ms budget slices → 1.5 s total
  with **8** long tasks (max 196 ms) vs ≤1 for the single-shot apply. Rejected.
- **Viewport-scoping state wouldn't help.** The rebuild cost is resident in the
  tiles (features × vertices), not in how many ids carry state; ancestor tiles
  contain every visible feature anyway.
- **The tile policy is the real bound.** With the pyramid grid archive
  (bounded features/tile) the same switch settles in **1.15 s** vs 1.7 s on the
  old no-limits archive. Per-switch floor = one bucket rebuild over cached
  tiles, which the per-tile byte/feature budget caps independently of city size.

Values-in-tiles (one archive per result-set) was rejected on build cost:
~52 s tippecanoe per metric per generation (× ~20 metrics ≈ 17 min per rebuild,
~800 MB/project).

## Implemented bound

Transport (`?format=arrays` + `/indicator-results/feature-ids`, shared framing
`u32le header-len + header JSON + payload`):

- **ids sidecar** per (grain, generation): 16 B/feature raw uuids in canonical
  order (sorted by string form), `Cache-Control: immutable` when addressed with
  the current generation's `?v=` — fetched once per generation, not per metric.
  Rome: 3.26 MB, decoded to strings in 26 ms, memoized client-side.
- **values payload** per metric: float64le positional against that order,
  NaN = no value. Rome: **1.63 MB raw, 0.53–1.00 MB gzipped** (vs 5.58 MB), and
  parse is a `Float64Array` view — 0 ms against 32 ms JSON.parse + 36–68 ms
  Record copy. `ids_digest` in the header pins the pairing; on mismatch the
  client refetches the id list once, cache-bypassed.

Apply (`applyFeatureValues` / `clearFeatureValues`):

- single-shot columnar loop (50–98 ms for 203k), NaN skipped;
- replacing a metric wipes the source layer's state in one
  `removeFeatureState(source, sourceLayer)` call (0.2 ms) instead of the O(n)
  per-id removal diff, and re-sets the active hover (one call).

Every per-switch term is now bounded: payload 8 B/feature (~6.4× smaller wire),
zero parse, one O(n) write loop, and one bucket rebuild capped by the tile
policy's per-tile budget. The JSON representation stays for exports and any
non-columnar consumer.

Parity: exercised end-to-end against the real app + real Rome DB
(`tests/integration/test_indicator_results_api.py` pins the contract; a full
sweep verified every JSON entry equals its positional slot exactly, all other
slots NaN, digests matched, 304s served on both formats).

## Reproduction

- Server stages + payload artifacts: session scratch `bench_values_server.py`
  against a read-only copy of the project DB.
- Browser: static harness (maplibre-gl + pmtiles + real grid archive) driven by
  Playwright headed Chromium; phases: fetch/parse, apply, switch, zoom,
  chunked-apply comparison, columnar wipe+set. CPU profile via CDP `Profiler`.
- New-policy archive built with `_build_archive` (52 s for Rome grid, 40 MB).

Caveats: settle walls are M4 Max + real GPU; slower hardware scales the bucket
rebuild roughly linearly. The e2e server walls above were measured without a
built map generation (memo-cold: scope + sort recomputed per call ≈ +500 ms);
production requests after the first hit the per-generation memo.

## 2026-09 tile-first completion

The original columnar path still transferred one float64 per reporting feature
for metrics subsequently baked together into the layer archive. Those columns
were no longer needed for painting; they survived only to classify the scale and
draw the distribution. Baked metrics now request `format=summary`: an exact count
plus 101 evenly spaced R-7 quantiles. At the Rome reporting scope above this caps
the numeric distribution at **808 bytes** rather than **1,627,536 bytes**, a
**99.95% reduction** before framing/JSON overhead, and eliminates the UUID
sidecar and MapLibre feature-state join entirely. Non-baked metrics retain the
exact positional arrays contract.

The summary is intentionally a distribution sample, not fabricated exact bins.
The chart labels it accordingly and reports the exact represented value count.
Fixed-domain indicators (including 0–100 accessibility results) retain identical
breaks; data-derived scales use the same bounded-percentile convention already
used by tiled input layers. Cancellation, strict frame validation, an eight-entry
decoded-id LRU, and compact typed filtering bound the remaining client work.
