# Population sources: one method, each product read natively

Different products give different totals (they are different data). What must not differ
is how they are read and allocated. This is the contract, and what each product is.

## The method (identical for every source)

1. **Read the product on its own grid, never resampled** (the one exception is the
   legacy-parity option below). The raster is read in its native
   CRS and pixel grid; a clip is a pixel-exact window of it. A mosaic (several GHSL tiles,
   several countries' WorldPop files) copies source pixels onto one grid and refuses a
   source that is not on that grid rather than resampling it.
2. **Allocate counts to the analysis lattice conservatively.** When the source sits on
   the lattice (GHSL on the Standard grid: ESRI:54009, 100 m, origin 0,0) each cell is an
   exact integer block sum. Otherwise (WorldPop in EPSG:4326, an upload in another CRS)
   each cell is the area-weighted overlay of the source pixels (exactextract, polygons
   reprojected to the raster's CRS, never the raster to the polygons). Both are the same
   estimator; the first is exact, the second assumes uniformity inside a source pixel.
   Either way the audit checks the cells sum to the raster's own total.
   `tests/unit/test_population_source_consistency.py` pins this: one smooth field,
   rasterised natively as each product, gives the same cells and ids, totals within 0.04%
   of the true integral (asserted at 0.2%), and cells within 1% of each other (worst
   measured 0.96%, median 0.2%; asserted at 2%).
3. **One lattice, whatever the source.** For the lattice methods (the Standard grid and
   the fishnet) which cells exist is a property of the lattice and the region, never of
   the dataset, so switching source changes values, not cells. (`raster_pixels` is one
   cell per pixel of the raster, by definition.)
4. **NoData is decided once.** Inside the analysis region it follows `nodata_policy`
   (`zero` for every built-in product: NoData there is unpopulated or unmodelled ground);
   a buffer-only cell with no valid data, or one that hangs off the raster, is unknown. A
   cell of the analysis region that hangs off the raster is an error, never a smaller
   number. A count raster with negative values is refused (an untagged sentinel would be
   summed).
5. **The fetch covers every cell that touches the region**, whatever the buffer. For the
   Standard grid the fetch area is derived from the lattice itself: the region's bounds
   in the lattice CRS, rounded out to whole cells, plus one, reprojected back. A margin
   in ground metres cannot do it: a cell is square in the lattice CRS, not on the ground
   (about 17% taller than nominal at 60 degrees north). A fishnet reaches 1.5 sides past
   the region (it is rotated against lon/lat); `raster_pixels` needs nothing.
6. **Provenance records what was read, not what was asked for:** the product and release,
   the vintage used and whether it is a projection (GHSL says which epochs are; WorldPop
   does not, so it is unknown), the countries consulted, and whether the file is *proven*
   to be the dataset it is cited as (a fetch builds it from the product; an upload is
   checked against the dataset's CRS and pixel size, or its SHA-256). Every grid method
   records it (`ingestion_run.details_json["population_source"]`). The year the project
   asked for is the project's own target year and is not recorded on a run (a run is
   reused whenever the same product recurs, so it would go stale): the Data page sets the
   vintage used against it, and cites only a dataset the file is proven to be.

## The products (checked 2026-10-06)

| | GHS-POP R2023A | WorldPop R2025A | Upload |
|---|---|---|---|
| Native grid | ESRI:54009, 100 m, 1,000 km tiles R1-R18 x C1-C36 (375 hold data) | EPSG:4326, 3 arc-second (0.00083333333 deg), one file per country | the file's own |
| Epochs | 1975-2030 every 5 years; 2025 and 2030 are projections | constrained 2015-2030; the unconstrained variant is a separate 2000-2020 UN-adjusted release | |
| Finest published | 100 m (GHS-POP has no finer grid; GHS-WUP-POP R2025A is 1 km only) | 100 m (global); 1 km mosaics only | |
| Certified as | `ghsl_ghs_pop_r2023a` | `worldpop_r2025a` / `worldpop_unadj_2000_2020` | `ghs_pop_2023a` (ESRI:54009, 100 m) or `custom:<sha256>` |
| Borders | seamless | one raster per country, and one for each overseas department or territory (French Guiana, Reunion, Svalbard, Bonaire...): a region that reaches a border also gets the neighbours' rasters (bundled Natural Earth map-unit outlines, so each such unit has its own) | |

The Standard grid defaults to the 100 m level, the finest of the ladder; 200, 500 and
1000 m are exact aggregations of it.

## Legacy parity: `raster_pixels` with `resample_m`

Legacy GHSCI (main, since v4.15) does not read the product on its own grid. It clips the
raster to the buffered region's bounds (whole source pixels, `gdal.Translate(projWin=…)`),
resamples the clip with GDAL's `sum` onto 100 m cells in the project CRS, on a lattice GDAL
anchors at the clip's corner, and stores each cell's value as an integer.
`aggregation: {method: raster_pixels, resample_m: 100}` with `population.round_value: true`
builds that grid inside ghsci, in the project's `metric_crs`, with the same rasterio calls.
On legacy's Las Palmas 2025 example it gives legacy's lattice and the same integer on
every cell (raw values agree to 6e-9 across GDAL builds).

It exists to reproduce legacy results, not as a method: GDAL's `sum` conserves the total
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

- At coarse lattice levels the region total is Σ cell x overlap fraction, which assumes
  the population is uniform inside a boundary cell: at 1000 m on a coastal city that was
  11.9% low against the raster's own sum over the region (-0.5% at 200 m, -3.8% at 500 m;
  exact at 100 m, where a cell is a pixel). The same for every source.
- WorldPop's per-pixel allocation to a 100 m cell assumes uniformity inside the 3 arc-second
  pixel (about 0.75 ha); GHSL aligned has no such assumption.

- Each neighbouring country's whole national file is downloaded (the server ignores
  `Range`) before its window is cut, and the outlines that choose the neighbours are
  generalised (about a kilometre) with 2 km of slack: a border town beside a large country
  downloads that country's file even when its window turns out empty.

## Maintaining the bundled data

- GHSL tile index: `_GHSL_LAND_TILES` in `loaders/builtins/_population_fetch.py` (HEAD each
  slot to regenerate).
- Country outlines (Natural Earth map units keyed by WorldPop's own codes): `scripts/build_country_boundaries.py` rebuilds
  `loaders/data/country_boundaries_ne_10m.parquet` from Natural Earth 10m (public domain)
  and WorldPop's directory listing.
