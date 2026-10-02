# Results map: one shared grid source vs two (MapLibre 6.11.2)

**Date** 2026-10-02 · **Machine** Apple M4 Max, macOS 15.7, Chromium 153 (full
browser, new headless, real GPU through ANGLE Metal) · **Libraries** maplibre-gl
6.11.2, pmtiles 4.5.0.

The results surface and the "Population" input layer draw the same grid PMTiles
archive through two vector sources: `result-mvt-grid_cell` and `mvt-grid_cell`. The
frontend review's D3 asked whether one shared source should replace them. The rule
was set in advance: adopt it only if it wins initial load **and** does not lose the
metric switch.

**Verdict: keep two sources.** A shared source loses every metric switch. The
duplicate requests that motivated D3 are real, and one of them can blank a tile, so
the protocol handler now shares identical in-flight tile requests instead
(`svelte/src/lib/components/layers/pmtilesProtocol.ts`).

## Method

- **Fixtures:** grids from `scripts/make_grid_pmtiles_fixture.py`, the server's own
  tippecanoe pyramid (overview blocks below z12, native cells from z12), with
  100 m cells:

  | cells | archive | fitted zoom (800×600) | tiles in view: fit / native z12.5 |
  |---|---|---|---|
  | 14,884 | 1.70 MB | 11.9 | 1 / 4 |
  | 50,176 | 5.99 MB | 11.0 | 6 / 4 |
  | 149,769 | 17.76 MB | 10.2 | 4 / 4 |

- **Protocol:** registered as the app registers it, `new Protocol()` and
  `addProtocol('pmtiles', protocol.tile)`.
- **Serving:** a local HTTP/1.1 server answering ranges with 206 and production's
  headers (`private, max-age=31536000, immutable`, ETag, no 304). It is not Playwright
  routing, which disables the HTTP cache.
- **Paint:** the app's shapes. The input fill is a 5-class step on `population_total`
  with the display filter; the results fill is a 5-class step on a baked metric with
  the presence/hover opacity case.
- **Configurations:**
  - **A**: two sources, today.
  - **B**: one source with all four layers. Filter and layout differ, so four layer
    families.
  - **Bm**: one source with filter and layout aligned, so each pair shares a bucket
    (D3's best case).
  - **Ad**: A with identical in-flight `pmtiles://` requests sharing one fetch.
- **Runs:** 5 interleaved runs per configuration, view (fit, native z12.5) and cache
  mode:
  - `http`: Chrome's HTTP cache in play, as on macOS and Linux;
  - `nostore`: a Windows user agent, for which pmtiles sends `cache: 'no-store'`.

  A further 3 runs per combination used 40 ms latency and 40 Mbit/s emulation, plus a
  spot check on Google Chrome 154 stable.
- **Per run:** load to `idle`; 10 alternating metric switches (the app's three
  slug-dependent `setPaintProperty` calls per switch), each to `idle`; a flicker
  probe (`queryRenderedFeatures` on the input fill at every frame of a switch); then
  an 8-step zoom run.

## Results (medians)

| cells | view | load ms localhost A / Ad / B / Bm | load ms at 40 ms, 40 Mbit/s A / Ad / B / Bm | switch ms A / Ad / B / Bm |
|---|---|---|---|---|
| 14,884 | fit | 118 / 121 / 121 / 103 | 466 / 452 / 468 / 447 | 36 / 36 / 64 / 42 |
| 14,884 | native | 194 / 195 / 196 / 147 | 587 / 540 / 544 / 494 | 65 / 64 / 98 / 81 |
| 50,176 | fit | 259 / 260 / 256 / 211 | 1027 / 666 / 650 / 609 | 97 / 98 / 147 / 109 |
| 50,176 | native | 318 / 325 / 310 / 244 | 836 / 690 / 690 / 617 | 116 / 118 / 209 / 147 |
| 149,769 | fit | 208 / 210 / 218 / 160 | 581 / 567 / 566 / 518 | 80 / 80 / 114 / 81 |
| 149,769 | native | 365 / 363 / 319 / 274 | 921 / 731 / 709 / 683 | 134 / 132 / 234 / 160 |

- **Metric switch:**
  - B is 1.42–1.79× slower than A; P(B slower) is 0.88–1.00.
  - Bm is 1.01–1.27× slower; P is 0.72–0.89.
  - Ad matches A.
  - No configuration produced a long animation frame, flickered, or fetched anything
    during a switch.
- **Initial load:**
  - On localhost B ties A, and Bm is 13–25% faster.
  - On the emulated network B and Bm both beat A. Ad beats A by the same margin as B,
    so that gain comes from removing A's duplicate requests, not from sharing a
    source.
- **Zoom run on the network:** A is 21–31% slower than B and Ad.
- **Duplicates in A:**
  - With `no-store` (Windows Chrome and Edge), A sends twice the requests and bytes:
    2,429 KB vs 1,223 KB at 150k native.
  - Under latency, Chrome's HTTP cache does not absorb them either: A put 1.6–1.9×
    B's bytes on the wire.

## Why a shared source loses the switch

A data-driven paint change re-lays out the whole source in MapLibre 6.11.2.
1. `Style.setPaintProperty` asks the layer whether the old or new value is
   data-driven; if so, `_updateLayer` marks the layer's **source** for reload.
2. `TileManager.reload()` re-parses every in-view tile, from memory with no fetch.
3. The worker builds a bucket for **every layer family** of that source.

In B and Bm, 100% of the input fill's in-view buckets were rebuilt on all 600
switches, against 0% in A and Ad. Reloading tiles keep their old buckets until the
new ones swap in, so nothing flickers. The cost shows as time to `idle`.

Two more costs follow from the same code path, by reading rather than measurement:
- In a shared source, a visibility toggle, a filter change (the population cutoff)
  or the results layers mounting would each reload both pairs.
- Bm's shared bucket breaks as soon as the two pairs' filter or layout differ.

## A duplicate request can blank a tile

When both sources request the same range at the same moment at localhost latency,
Chrome's HTTP cache can return a truncated body to the second request. The net-log
shows the sequence:
1. The first request delivered all 358,695 bytes.
2. The duplicate waited on the cache entry, then fetched only the head fragment the
   sparse entry lacked (`If-Range`).
3. It ended after 1,508 bytes.

`fetch` rejected and MapLibre marked the tile errored on `result-mvt-grid_cell`.
`reload` skips errored tiles, so it stays unpainted while in view.

It reproduced in 5 of 5 A runs at 150k cells (fit, first zoom step), and 3 of 3 on
Chrome 154 stable. It never occurred in Ad, B, Bm, A with `no-store`, or A under
40 ms latency (0 of 36). Whether production latency is ever low enough is
unverified.

## Decision

- **Keep two sources.**
- **Share identical in-flight tile requests** in the protocol handler (Ad). It keeps
  A's switch cost, and has B's request and byte counts and network load and zoom
  gains, with no tile errors.
- **Implementation:**
  - The shared fetch aborts only when every caller has given up.
  - Each caller gets its own copy of the bytes, because MapLibre transfers them to a
    worker.
  - Only requests in flight together are joined, so a source that mounts after the
    first fetch has landed fetches again.
- **Checks:**
  - `pmtilesProtocol.test.ts`: one fetch, a copy each, abort semantics.
  - The deterministic journey "with Population on, a zoom fetches each archive range
    once" fails without the shared fetch (4 ranges requested twice).
