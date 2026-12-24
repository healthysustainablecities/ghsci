# Population sources: one method, each product read natively

Different products give different totals (they are different data). What must not differ
is how they are read, allocated and used. This is the contract, and what each product is.

## The method (identical for every source)

1. **Read the product on its own grid, never resampled** (the one exception is the
   legacy-parity option below). The raster is read in its native
   CRS and pixel grid; a clip is a pixel-exact window of it. A mosaic (several GHSL tiles,
   several countries' WorldPop files) copies source pixels onto one grid and refuses a
   source that is not on that grid rather than resampling it. A WorldPop window that
   reaches past a national file's edge reads that ground as NoData instead of stopping
   there: national files are cropped tight to their country, and the ground past the edge
   is another country's or the sea.
2. **Allocate counts to the analysis lattice conservatively.** When the source sits on
   the lattice (GHSL on the canonical grid: ESRI:54009, 100 m, origin 0,0) each cell is an
   exact integer block sum. Otherwise (WorldPop in EPSG:4326, an upload in another CRS)
   each cell is the area-weighted overlay of the source pixels (exactextract, polygons
   reprojected to the raster's CRS, never the raster to the polygons). Both are the same
   estimator; the first is exact, the second assumes uniformity inside a source pixel.
   Either way the audit checks the cells sum to the raster's own total.
   `tests/unit/test_population_source_consistency.py` pins this: one smooth field,
   rasterised natively as each product, gives the same cells and ids, region totals
   within 0.02% of the true integral (GHS-POP -0.02%, WorldPop +0.0001%; asserted at
   0.2%), and cells within 1% of each other (worst measured 0.96%, median 0.2%; asserted
   at 2%).
3. **A boundary cell brings the people its pixels put inside the region.** Population is
   extensive, so a cell straddling the analysis-region boundary contributes its
   population times `analysis_region_overlap_fraction`: the share of its people inside
   the region, measured on the source pixels with the estimator that gave the cell its
   value (the sum of each pixel's value times the part of it inside both the cell and the
   region, over the cell's value). It assumes uniformity only inside a source pixel, never
   across the cell. Where a cell is one source pixel (GHS-POP on the 100 m level,
   `raster_pixels`) the share is the cell's geodesic area fraction; a cell holding no
   population keeps its area fraction. The geometric fact is stored alongside as
   `analysis_region_area_fraction` and decides membership: any cell whose area reaches
   into the region has a containment edge. As a result a region's population is the
   same at every grid and level. Measured on Las Palmas (GHS-POP 2025), the area share
   it replaced lost 0.49% of the people at 200 m, 3.85% at 500 m and 11.88% at 1000 m
   (it put a coastal city's people in the sea), 0.20% on a 100 m fishnet and 0.21% with
   WorldPop at 100 m.
4. **One lattice, whatever the source.** For the lattice methods (the canonical grid and
   the fishnet) which cells exist, and how much of each lies inside the region, is a
   property of the lattice and the region, never of the dataset, so switching source
   changes values (and the population shares of boundary cells), not cells.
   (`raster_pixels` is one cell per pixel of the raster, by definition.)
5. **NoData is decided once.** NoData means what `nodata_policy` says, in the analysis
   region and in the buffer alike: `zero` for every built-in product, because NoData
   there is unpopulated or unmodelled ground (WorldPop's constrained rasters spell
   unsettled land NoData). In the buffer a strict policy records "unknown" plus a
   diagnostic instead of failing the run. Only a cell that hangs off the raster is
   unknown, never the partial sum of its covered part; inside the analysis region that is
   an error, never a smaller number. A count raster with negative values is refused (an
   untagged sentinel would be summed). Buffer cells matter: the sample points near the
   boundary reach them in their neighbourhood densities.
6. **The fetch covers every cell that touches the region**, whatever the buffer. For the
   canonical grid the fetch area is derived from the lattice itself: the region's bounds
   in the lattice CRS, rounded out to whole cells, plus one, reprojected back. A margin
   in ground metres cannot do it: a cell is square in the lattice CRS, not on the ground
   (about 17% taller than nominal at 60 degrees north). A fishnet reaches 1.5 sides past
   the region (it is rotated against lon/lat); `raster_pixels` needs nothing.
7. **Provenance records what was read, not what was asked for:** the product and release,
   the vintage used and whether it is a projection (GHSL says which epochs are; WorldPop
   does not, so it is unknown), the countries whose rasters were read (and a warning
   naming any neighbour WorldPop publishes no raster for), and whether the file is
   *proven* to be the dataset it is cited as (a fetch proves only the product it fetched;
   an upload is checked against the dataset's CRS and pixel size, or its SHA-256). Every
   grid method records it (`ingestion_run.details_json["population_source"]`); the
   dataset's certification, its citation and DOI included, is in the registry and, on the
   canonical grid, copied into the allocation manifest. The year the project asked for is the project's own target year and
   is not recorded on a run (a run is reused whenever the same product recurs, so it would
   go stale): the Data page sets the vintage used against it, and cites only a dataset
   the file is proven to be.

## How population is used

| Output | Definition | What to know |
|---|---|---|
| `population_per_sqkm` (grid cell) | the cell's population / its `area_km2` | `area_km2` is the cell's true (geodesic, WGS84) area. A "100 m" World Mollweide cell is not one hectare of ground: PROJ's Mollweide is equal-area on a sphere of radius *a*, so its true area is (1-e²)/(1-e² sin²φ)² ha, -0.67% at the equator, -0.38% at 28°N, +0.15% at 51.5°N, +0.34% at 60°N. Zoomed-out map blocks show the block's people per km² (the mean of its cells' densities; the cells are equal-area). |
| `region_population`, `pop_per_sqkm` | the sum of cell population times its share inside the region; over the region's geodesic area | The same at every grid and level. The region is the project's polygon as given (repaired once if it is invalid): a polygon that includes water or countryside gives a gross density. |
| `sp_local_nh_avg_pop_density`, then `local_nh_population_density` | per network node, the mean density of the distinct grid cells holding the nodes reachable within 1,000 m of network distance (legacy GHSCI); a sample point takes the proximity-weighted mean of its edge's two end nodes | A cell with no population value leaves the population mean but keeps its junctions in intersection density; a node that reaches no cell with a value is unknown, not 0. The definition depends on the grain: the union of reached cells grows with the cell size. |
| `pop_*` (region) | the population-weighted mean of the grid values, each cell weighted by its population times its share inside the region, over the cells that have a value | The walkability family (`pop_walkability`, `pop_daily_living`, `pop_nh_*`) has a value only in cells with a street sample point (97.2% of Las Palmas' residents at 100 m). The `pop_pct_access_*` grids are the same: a cell's access score is the mean of its sample points' scores, so a cell without one has no value. |
| `mean_*` (region) | the plain mean of the same grid values over the cells that have a value, each cell counted once, whatever its people | Legacy GHSCI's `local_*` city columns. A city of mostly empty squares has a lower plain mean of a population density than its people experience; the `pop_*` figure is the one that answers "where people live". |
| `sample_points.origin_pop_threshold` | off by default; on at 1 person in projects created on Standard | When on, it gates origins on the whole cell's population, so it means "people per cell" at the chosen grain. |

## The products (checked 2026-10-07)

WorldPop has one version here, the **constrained** estimates of R2025A, which place
people on built-up land only. Until 2026-12 a project could choose the unconstrained
ones, which spread them over all land. They were dropped because this app works at
100 m: spread over parks, water edges and fields, they understate density where people
live. R2025A publishes no unconstrained 100 m raster, so that choice meant a release
that ends in 2020. The weak point of the constrained ones is a settlement the
building data misses, which gets nobody.

| | GHS-POP R2023A | WorldPop R2025A | Upload |
|---|---|---|---|
| Native grid | ESRI:54009, 100 m, 1,000 km tiles R1-R18 x C1-C36 (375 hold data; the last column, C36, is 1,082 km wide) | EPSG:4326, 3 arc-second (0.00083333333 deg), one file per country | the file's own |
| Epochs | 1975-2030 every 5 years (the nearest is used); 2025 and 2030 are projections | 2015-2030, every year | |
| Finest published | 100 m (GHS-POP has no finer grid; GHS-WUP-POP R2025A is 1 km only) | 100 m (global); 1 km mosaics only | |
| Certified as | `ghsl_ghs_pop_r2023a` | `worldpop_r2025a` | `ghs_pop_2023a` (ESRI:54009, 100 m) or `custom:<sha256>` |
| Cited as | Schiavina, Freire, MacManus (2023), doi:10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE | Bondarenko et al. (2025), doi:10.5258/SOTON/WP00839 | as declared |
| Borders | seamless | one raster per country, and one for each overseas department or territory (French Guiana, Reunion, Svalbard, Bonaire...): a region that reaches a border also gets the neighbours' rasters (bundled Natural Earth map-unit outlines, so each such unit has its own) | |

The canonical grid defaults to the 100 m level, the finest of the ladder; every coarser
100 m step up to 1000 m is an exact aggregation of it, and a boundary cell at any level brings the people
its 100 m pixels put inside the region.

## Legacy GHSCI's grid: `legacy_grid`

Legacy GHSCI (main, since v4.15) does not read the product on its own grid. It clips the
raster to the buffered region's bounds (whole source pixels, `gdal.Translate(projWin=…)`),
resamples the clip with GDAL's `sum` onto 100 m cells in the project CRS, on a lattice GDAL
anchors at the clip's corner, and stores each cell's value as an integer.
`aggregation: {method: legacy_grid}` builds that grid inside ghsci, in the
project's `metric_crs`, with the same rasterio calls, and stores whole people on it. The
resolver hands the loader `raster_pixels` with `resample_m: 100` and `round_value: true`,
which can also be spelled out by hand.
On legacy's Las Palmas 2025 example it gives legacy's lattice and the same integer on
every cell (raw values agree to 6e-9 across GDAL builds).

It was the default from 2026-10-08 to 2026-11-08, and projects created in the app start on
it again since 2026-12-23, so that results continued the legacy
series (`METHODOLOGY_DECISIONS.md`, "The default method is legacy GHSCI 4.16"); the
canonical grid, the backend default since ([ADR 0021](../adr/0021-one-cell-transfer-rule.md)), is
the more exact choice. GDAL's `sum` conserves the total
but weights source pixels by approximate coverage, so a cell differs from exact area
weighting by up to about a quarter of its population (20% of the Las Palmas cells round to
a different integer), and every cell blends several source pixels. It requires
`value_semantics: count` on the source.

The grid is half of legacy's population figures. Legacy's region population counts every
cell that touches the region whole, where ghsci counts each border cell's share inside
the region. `methodology: legacy_v4_16` switches the region statistics to legacy's rule. With
the grid above and `round_value: true`, Las Palmas then gives legacy's 379,235 people and
10,192 people per km².

## Access (2026)

Both products are distributed as whole files, so a fetch downloads once and windows
locally (the result is cached and shared across projects):

- **GHSL**: JRC Open Data zips (one per tile). They are deflated archives, so a partial
  read over HTTP is not possible. Cloud-optimised mirrors exist (STAC Index) but are third
  party and lossy (values quantised to 0.01), so they are not "the product" and are not used.
  Earth Engine needs an account and its own projection.
- **WorldPop**: GeoTIFFs on `data.worldpop.org`, which answers a `Range` request with the
  whole file (HTTP 200, not 206), so windowed reads are not possible there either. A STAC API
  (`api.stac.worldpop.org`) lists the items per country and year, with release, size and
  statistics; it is a possible later source of discovery and integrity checks, but its
  geometries are national bounding boxes (USA and RUS span the antimeridian), so it cannot
  by itself say which countries a region reaches.
- A finer product exists (Meta HRSL, 30 m) but covers about 190 countries, not China or
  Russia, and mostly 2015-2020; it is not a drop-in for a global default.

## Known limits

- An off-frame source (WorldPop on the canonical grid, any source on a fishnet) is
  allocated, and its boundary cells apportioned, assuming uniformity inside a source
  pixel (WorldPop's 3 arc-second pixel is about 0.75 ha). GHS-POP on the canonical grid
  has no such assumption.
- WorldPop publishes no raster for some codes (measured for 2020: 7, among them the
  Vatican). A neighbour without one reads as unpopulated, and the run's warnings name
  it; a project in such a country must use GHSL.
- Each neighbouring country's whole national file is downloaded (the server ignores
  `Range`) before its window is cut, and the outlines that choose the neighbours are
  generalised (about a kilometre) with 2 km of slack: a border town beside a large country
  downloads that country's file even when its window turns out empty.
- GHSL clips are cached per region, but the tiles they are cut from are not: each new
  region extent downloads its tiles again (Rome needs two, about 94 MB).
- Region totals no longer depend on the grain, but the indicators do (see
  `METHODOLOGY_DECISIONS.md` section 2): compare cities at a common cell size.

## Maintaining the bundled data

- GHSL tile index: `_GHSL_LAND_TILES` in `loaders/builtins/_population_fetch.py` (HEAD each
  slot to regenerate).
- Country outlines (Natural Earth map units keyed by WorldPop's own codes): `scripts/build_country_boundaries.py` rebuilds
  `loaders/data/country_boundaries_ne_10m.parquet` from Natural Earth 10m (public domain)
  and WorldPop's directory listing.
