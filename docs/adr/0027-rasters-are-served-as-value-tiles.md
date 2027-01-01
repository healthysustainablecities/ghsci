# 27. Every raster on the map is served as value tiles by the API

- **Status:** Accepted, built, 2026-12-14, revised 2026-12-15. The owner chose this design after the tests below. The grid's layers were checked on real Rome and Las Palmas on 2026-12-16 ([ADR 0028](0028-grid-values-are-stored-as-raster-files.md), "All slices inside the app"); what is still open is under "Not proven yet".
- **Deciders:** Rossano (owner)
- **Supersedes:**
  - [ADR 0015](0015-grid-block-pyramid-and-indicator-tiles.md), except decision 7 (the block rule), which this ADR keeps.
  - [ADR 0012](0012-metro-results-paint-from-baked-tiles.md) for the grid: the grid archive with baked indicator values.
- **Amends:** [ADR 0022](0022-raster-layers-are-loaders.md), stage 4. The satellite composites reach the map through the same tiles, read from the loaders' own files, not as one whole band in JSON.
- **Related:**
  - **Code being replaced:**
    - `src/ghsci/spatial/grid_pyramid.py`
    - `src/ghsci/spatial/pmtiles.py` (`MAX_BAKED_INDICATORS`, `_BAKE_PLAN_VERSION`)
    - `src/ghsci/api/routes/layers.py` (`?indicator=`)
    - `src/ghsci/api/layer_raster.py`
  - **Rules kept:**
    - `src/ghsci/storage/interfaces/feature.py` (`block_rule`)
    - `src/ghsci/storage/duckdb/tile.py` (`pop_weighted_block_agg_sql`)
    - `src/ghsci/distributions.py` (`percentile_sample`)
  - **Infrastructure reused:**
    - `src/ghsci/api/dependencies.py` (`require_project`)
    - `src/ghsci/storage/sqlite/tile_cache.py`
    - `src/ghsci/api/maintenance_service.py`
  - **Frontend:**
    - `svelte/src/lib/choropleth/` (`classification.ts`, `fixedScales.ts`)
    - `svelte/src/lib/components/results/choroplethOpacity.ts`
    - `svelte/src/lib/components/layers/layerCatalog.ts`
    - `svelte/src/lib/components/layers/RasterLayer.svelte`
    - `svelte/src/lib/components/results/ResultsMapImplementation.svelte`
  - **Other ADRs:**
    - [ADR 0005](0005-single-worker-api-retained.md): one API process.
    - [ADR 0008](0008-server-edition-first-cloud-compatible.md) D2: asset locations are relative keys.

**Changed by [ADR 0028](0028-grid-values-are-stored-as-raster-files.md), decision 11.** The map no longer has copies of the grid's values: it reads the stored layers, at their full float64 precision. What that replaces below:
- **Decision 2, grid rasters:** the float32 file per result set and the three bands of a weighted one. Values, population and reporting scope are now three files, and a small record per map layer names them. What a cell shows is the same.
- **Decision 5:** a grid raster in `rasters/` is that record, `{key}.json`, with the scope masks beside it, `{mask key}.scope.tif`. The key is the digest of the record, which holds the digests of the files.
- **Decision 6:** a key is the name of a record or of a composite's file. A layer that is missing, damaged or of another grid is 404.

**Changed by the heat-inputs-as-layers change (2026-12-21).** A layer is named by its id, not by its feature type: the Population layer is `population`, and the ten heat inputs are layers of their own (`heat_*`), four are satellite composites and six are stored grid layers, all served as value rasters like Population. The registry in `layer_registry.py` is keyed by id. Tile, GeoJSON and export URLs still name the feature type. Spec: `docs/superpowers/specs/2026-12-20-heat-inputs-as-layers-design.md`.

Composites, the tiles and their encoding, the block rule and the browser side did not change.

## Context

Every grid the app builds is a north-up lattice:
- **Grid types:** canonical Mollweide, metric UTM, the legacy grid and the WorldPop pixel grid.
- **No rotation:** a rotated or sheared raster is rejected (`src/ghsci/loaders/builtins/_grid_registry.py:256-264`, and for every strategy `validate_raster_source` in `_raster_preflight.py:50-90`).
- **Cells:** each cell is the square at one column and row of a geotransform. Cells are never clipped, and only the cells that meet the region are stored.

Grid indicator values are therefore a raster with gaps. Each cell already carries its `row` and `col`; the lattice's CRS and geotransform are known to the grid loader (`RasterGridLoader._lattice_transform`, `_lattice_crs`, the canonical `GridDefinition`) but not stored, so the loader records them with its output. The satellite composites are rasters too: small files with NaN for no data, float32 for NDVI and float64 for the hot-season layers (`imagery/composite.py`, `imagery/legacy_grid.py`).

The map draws neither as a raster today:
- **Grid indicators** paint from polygons.
  - A baked PMTiles archive carries at most `MAX_BAKED_INDICATORS = 24` values per cell. That is more than its commit measured, which was 13 to 15, with little headroom.
  - Every other value comes from the dynamic tile route. That route needs a stored overview pyramid per grid (ADR 0015), two more tables per project and a build beside every run.
- **The Population layer** (`grid_cell` in `layerCatalog.ts`) paints the same polygons through the same pyramid.
- **Satellite composites** come as one whole band in base64 JSON, drawn on a canvas source that is added by hand.

## Decision

**What a colour says on a raster layer:** the class of the value of the cell under the pixel, inside the reporting scope. Zoomed out, where a pixel covers several cells, the colour is the class of the block rule's value over the in-scope cells whose centres fall in the pixel.

1. **The format follows the data.**
   - **Rasters:** values on a lattice, that is grid indicators, the Population layer and satellite composites.
   - **Vectors, on their current paths:** shapes that are the data, that is custom areas, the planned `zones`, network, POIs, open space, region and sample points.

2. **The stored files.**
   - **Grid rasters:** one tiled float32 GeoTIFF per result set (and one for the grid's population), in the grid's own CRS: 256 px blocks, DEFLATE with `PREDICTOR=3`, NaN for no data, no overviews. Without overviews it is not a COG; the tile route reads its blocks from local disk.
     - **What a cell holds:**
       - A value, only for cells inside the reporting scope with an `ok` result.
       - NaN for everything else: the buffer ring, results that are not `ok`, infinite values and cells never stored.
     - **Bands:** a count or a plain mean has one band. A population-weighted mean has three bands, all sharing one mask:
       - value × w,
       - w,
       - the value,

       where w is the population, with a missing population read as 0, as ADR 0015 does.
     - **Precision:** float32 is well inside the 1e-4 parity rule, and composites are float32 too.
   - **Composites:** read from the loaders' own files, band by band. No copy is made: each band shown gets a hard link into the project's raster directory (decision 5).
   - **One source of facts: the file.** `vmin`, `step`, the CRS, the geotransform and 101 percentiles (`percentile_sample`) are computed from the file when its TileJSON is first asked for. The TileJSON is cached like a tile, and serving it reads no database.
   - **Empty layers:** a layer with no finite value has no file.

3. **How a tile is made.** Two regimes meet at `exact_zoom`. That is the first zoom whose pixel, in Web Mercator metres, is smaller than the narrowest width of a cell transformed to Web Mercator anywhere on the grid.
   - **Below `exact_zoom`: whole-cell binning, which is exactly ADR 0015's rule.**
     - Each in-scope cell's centre goes to one tile pixel.
     - For each pixel, the server takes the count, sum and max of the cells it holds:
       - for counts, the max;
       - for plain means, sum ÷ count;
       - for population-weighted means, Σ(value × w) ÷ Σw, falling back to the plain mean where Σw = 0.
     - GDAL's resampling kernels are not used for this: `average` blends cells at the raster's edge and depends on the source extent, and rasterio has no `MAX` overviews.
   - **From `exact_zoom` up: a `nearest` warp.** Each pixel shows one cell's own value, so no tile pixel ever mixes two cells.
   - **Composites:** a `nearest` warp at every zoom. They have no counts, and the map has always shown their pixels.

4. **The encoding.** Each value becomes an integer code in an RGB PNG with no alpha:
   - `code = floor((value - vmin) / step + 0.5) + 1`, of the value's float32. The browser gives a class break its code by the same rule, so a cell whose value is the break is in the class above it. Two values with one code are one value on the map. The legend's counts compare the same float32 (`class_totals`);
   - code 0 means no data;
   - `step = (vmax - vmin) / (2^24 - 2)`, or 1 when `vmax == vmin`.

5. **Files and their lifecycle.**
   - **Where they live:** every raster the map reads is a file in the project's raster directory, `{artifact root}/rasters/`: a grid raster as `{digest}.tif`, a composite band as a hard link `{layer key}.v{RASTER_FORMAT_VERSION}.b{band}.tif` to the loader's file. The directory is the record, as tile generations are: no `file_asset` row, and the route resolves a key with no database read. The names are relative to the artifact root, so ADR 0008 D2 holds.
   - **The digest:** a hash of the result set, the reporting scope's generation, the grid and `RASTER_FORMAT_VERSION`. The version is bumped whenever the writer, the encoding or the block rule changes. A composite's key carries it too, so a bump is a new address for every raster.
   - **Writing:** a file is written atomically and never rewritten.
   - **Before the file exists:** the API gives the result set no tile URL, and the map says "Not on the map yet".
   - **Pruning:** a file no current result references is deleted when it is superseded, and by Settings → Maintenance. Deleting or resetting a project removes its files.
   - **Existing projects:** they get their files on their next run. Breaking them is acceptable.

6. **One tile route in the existing API.**
   - **Endpoints:**
     - tiles at `GET /api/v1/projects/{project_id}/rasters/{key}/{z}/{x}/{y}.png`;
     - a TileJSON at `…/rasters/{key}.json`.
   - **The key:** the file's name without `.tif`: a grid digest, or a composite's layer key, format version and band.
   - **Where URLs come from:** the indicator-results API and the layer manifest give the TileJSON URLs. The browser never computes a key.
   - **Access:**
     - `require_project` is the gate, as for every layer route.
     - `ensure_project_readable` is not applied: it answers 409 during a run, and these files do not change.
     - The key is validated and resolved in the project's store, never taken as a path. A missing file is 404.
   - **Answers:**
     - A tile with no value, or outside the bounds, is 204.
     - Answers are `private, immutable`.
     - Tiles are kept in the existing map tile cache (`storage/sqlite/tile_cache.py`), keyed by project, key and tile.
   - **Load:** renders run on threads under a limit of their own, so a burst of tiles leaves the rest of the API responsive.
   - **TileJSON contents:**
     - `bounds`;
     - `tileSize: 256`;
     - `minzoom`;
     - `maxzoom = exact_zoom + 2`, beyond which MapLibre overzooms;
     - `vmin`, `step`, the percentiles, the CRS as a PROJ string, the geotransform and `exact_zoom`. A PROJ string cannot carry a local datum (the British grid's lies about 125 m from WGS84 at London), so for such a lattice the geotransform is fitted to the coordinates proj4js computes from the string (`_client_transform`).

7. **The browser uses MapLibre's own features only** (pinned `maplibre-gl >=6.17 <6.19`).
   - **Values:** a `raster-dem` source decodes the integer code with custom encoding: `redFactor = 65536`, `greenFactor = 256`, `blueFactor = 1`, `baseShift = 0`. Codes up to 2^24 are exact in the shader's float32; decoded values would not be.
   - **Colour:**
     - A `color-relief` layer draws the codes, with `resampling: 'nearest'`.
     - Classes and breaks come from `$lib/choropleth`, cut on the TileJSON's percentiles for composites and Population, and on `/values` for indicators.
     - `color-relief` reads only `interpolate` with strictly ascending stops, so each class becomes a constant run of colour over its code interval, `[code(lower break), code(upper break) - 1]`.
     - Each interval is clipped to `[1, 2^24 - 1]`, and empty classes are dropped. A value at or above a break therefore takes the upper class, as in `classification.ts`. A fixed scale whose breaks fall outside the data, and a constant layer, still give valid stops.
     - Code 0, the display floor (`choroplethOpacity.ts`) and the Population threshold are transparent.
     - Recolouring is a paint change, with no request.
   - **A new key re-creates the source and the layer.** Swapping tiles under one source would paint old tiles, whose codes belong to the old `vmin` and `step`, with the new stops.
   - **Hover:**
     - The pointer is projected into the layer's CRS with proj4js, then rounded down by the geotransform. That gives the cell, drawn as a one-feature highlight.
     - The value is the code at the cell's centre in the `maxzoom` tile. There a pixel is at most a quarter of a cell, so it lies inside that cell.
     - This replaces hover on vector features for raster layers.
     - A tile that fails or times out means the value is unavailable, never that there is none: a read says so in a card at the place asked, a pinned card waits, and the tile is asked for again up to three times.
     - None of this waits for MapLibre's `idle`, which never comes while any tile in view hangs. Only hit-tested layers do.
     - A pinned card whose raster is no longer the one shown says its value is being updated, until the new value is read or the card closes.
     - A raster's pinned card stays that raster's. Where the new one has no value, or another layer is drawn over it, the card closes; it never becomes another layer's card. An area's or a vector layer's card does the same while its layer is on.
     - A raster answers the hover from the moment it is to be shown: while its TileJSON is fetched its answer is not ready, so nothing under it is read in its place. One that is hidden, or whose TileJSON fails, leaves the hover, and its card closes.

## Consequences

**Removed:**
- **The grid overview pyramid:** `grid_pyramid.py`, its build in publication and its contract test. Each edition gets a new migration that drops the pyramid tables; the checksummed migrations stay.
- **Grid tiles:** grid values on dynamic tiles (`?indicator=`), the grid's baked archive with `MAX_BAKED_INDICATORS`, and the `grid_cell` vector tiles behind the Population layer.
- **The old raster path:** the whole-band raster route (`layer_raster.py`) and the hand-added canvas source.

`grid_pyramid` alone reaches about 27 files; the plan names every one. Vector tiles for every other layer are unchanged. Reports and exports read grid geometry from the database and are not touched.

**Added:**
- **Backend:** one grid GeoTIFF writer and one tile route with its TileJSON. No new dependency: rasterio is already one.
- **Frontend:** proj4js (2.23.0, MIT).

**Works unchanged for:**
- **A new indicator:** one more file.
- **A rerun or a scenario:** another result set, so another file.
- **A new raster source:** its COG.

**Costs:**
- **Tile render time:** a whole-city overview tile of a population-weighted indicator is the slowest case. On the largest grid production has seen (1.38M cells, `duckdb/tile.py:280`):
  - **prototype:** a tile at z8–9 takes 33–67 ms, falling to 3–5 ms at z11, and a `nearest` tile from z12 takes 2–4 ms;
  - **built** (one thread, synthetic grid of that size): 8–15 ms at z10, 17–22 ms at z11 (`exact_zoom`), 9–15 ms at z12–13, `mean` to `weighted`. About 6 ms of a `nearest` tile is projecting its 65,536 pixel centres; the rest is reading and decoding the blocks.
- **Layer switch:** about 100 ms slower than reading the COG in the browser with deck.gl-raster.
- **Throughput:** one process serves about 6 cold views a second at 5–10 people and 5 at 25 (see "On the built path"). The owner sizes an instance for fewer than 20 people at once.

## What was measured

**Prototype setup:**
- **Grids:** real Rome, Milan and Las Palmas grids, and a WorldPop grid of Rome.
- **Stack:** nginx with HTTP/2 and one uvicorn process, as in production, with Playwright on the real GPU and CDP throttling.
- **Machine:** an M4 Max. Production hardware may be slower.
- **Code:** throwaway, none of it in the repo.
- **What the prototype did:** it used `nearest` tiles and decoded values, not codes, on the GPU.

**Prototype results:**
- **Colours:** all 50,139 Rome cell centres got the right class, including the 6,006 that sit exactly on a break.
- **Hover:** the right outline and value in Chromium, WebKit and Firefox. WorldPop scored 283/283, worst corner 0.00 cm.
- **Speed, Rome (fast machine / phone profile):**
  - layer switch: 158–192 ms / 357–371 ms;
  - recolour: 11–14 ms;
  - hover: 2–16 ms.
- **Load:** with 25 people changing view without pause, one process served 6–7.5 views a second. With a render limit, other API calls stayed at 9 ms median and 133 ms at worst; without it they took up to 4.2 s.

**Backend checks on synthetic data:**
- **Block rules:**
  - a lone count survives every overview zoom (nearest lost it at z8–10);
  - a weighted block gives Σvp ÷ Σp;
  - the zero-population fallback works.
- **Ruled out:** GDAL `average` blends cells at fine zooms (62 non-integer pixels from integer cells) and errs at the raster's edge (up to 9.15 at z8).
- **Timings:** the tile render times quoted under "Costs".

**On the built path** (`bench/bench_raster_tiles.py`, 2026-12-15):
- **Setup:** one uvicorn process of the real app, auth disabled, on the M4 Max. A synthetic 1175 × 1175 grid of 100 m Mollweide cells (1.38M) with a round city mask, written as publication writes it, once `mean` and once `weighted`.
- **A view:** a 1280 × 800 viewport, 6 requests at a time. Each person opens a new layer (TileJSON), then views z10, z11, z12 and z13 at random centres. Every tile is a cold render.
- **Other call:** `GET /api/v1/projects` every 100 ms, from its own thread and connection.
- **Not the prototype's method:** httpx over HTTP/1.1 with no nginx, all clients in one Python process, z10 tiles binned by the block rule, and a TileJSON on every layer switch.
- **First run:** 2.3–2.5 views a second at 5–25 people. Each tile built the Mollweide → Web Mercator PROJ pipeline about three times, ~6 ms each with the GIL held, and the `nearest` tiles went through a GDAL warp.
- **Fix:** one cached `Transformer` per CRS pair and thread, keyed by WKT, and `nearest` tiles as a numpy lookup of the projected pixel centres. A unit test holds the lookup equal to GDAL's `nearest` warp.
- **After the fix:**

  | people | views/s | tiles/s | other call p50 / max |
  |---|---|---|---|
  | 0 | – | – | 5.8 / 41.1 ms |
  | 5 | 5.98 | 148.3 | 5.4 / 127.5 ms |
  | 10 | 5.83 | 143.7 | 5.7 / 108.0 ms |
  | 25 | 4.97 | 122.8 | 7.1 / 120.4 ms |

- **Reading:** the other call stays near its idle median, and its worst case is 128 ms. Views a second fall at 25 people; the bench does not separate the server from its own single-process client. TileJSON facts take 97–127 ms. Cached tiles are not measured.

**Checked against the MapLibre 6.17 and 6.18 source:**
- **Empty tiles:** a 204 tile loads with no DEM and is skipped.
- **Nearest:** `resampling: 'nearest'` sets the DEM texture to `NEAREST`.
- **Precision:** codes and stops decode exactly up to 2^24 − 1, and the shader runs at `highp` on WebGL2.
- **Stops:** their number is bounded by `MAX_TEXTURE_SIZE`, which is at least 2048.

**Proven since the build:**
- **The frontend path in Chromium:** code decoding, class-run stops and `nearest` sampling. The e2e reads 20 cell centres covering 7 classes, and hovers 10, on generated value tiles.

## Not proven yet

- **Views per second:** the design's ~6 a second is met at 5 and 10 people (5.98, 5.83) and not at 25 (4.97), on synthetic data and this machine only (above).
- **A real phone and production hardware.**
- **WebKit and Firefox** on the built path.
- **Hovering on real cities:** the value under the pointer against `/values`.
- **Composites on real data:** NDVI and LST.
- **proj4js** on the PROJ strings of every grid CRS. Tested: UTM 28N, Mollweide, EPSG:4326.
- **Scenarios** (parked) and **`zones`** (not built).

## Alternatives considered

- **deck.gl-raster, reading the COG in the browser.**
  - **For it:** no server work, sharper edges, and a switch about 100 ms faster.
  - **Against it:** 190 KB of browser code, a worker and shader setup, and a 1–2.5 s first view on slow networks. It is a 0.x library from 2025 with three core contributors, on deck.gl 9 with v10 in alpha.
  - **Kept as the fallback:** it reads the same files, so it is the path if concurrency outgrows a process, or for static hosting.
- **rio-tiler or TiTiler.**
  - On coarse tiles rio-tiler warps at source resolution and then decimates, so it cannot apply the block rule. It differed by up to 41.7 at z8.
  - TiTiler's generic router reads any file through `url=`, and a TiTiler service is a second process to deploy.
- **Coloured PNG tiles from the server.** Every recolour and every hover becomes a request: 340 ms and 154 ms on the phone profile.
- **Value tiles baked into PMTiles.** On Rome at 10 m: a 25-minute build, 1.7 GB of memory and 364 MB on disk.
- **WebGPU.** Not production-ready in MapLibre GL JS, deck.gl 9.4 or deck.gl-raster.
- **Cell outlines at close zoom.** Dropped by the owner. Colour changes show where cells meet, and the hovered cell is highlighted.
