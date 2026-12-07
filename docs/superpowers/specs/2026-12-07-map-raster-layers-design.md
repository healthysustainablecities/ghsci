# The satellite layers on the map, and a layer panel by theme

Short design for stage 4 of `2026-12-03-sources-and-indices-design.md`. Approved by the
owner on 2026-12-07, after mock-ups.

## What a colour says

- **NDVI, year:** this pixel's mean vegetation index over the year. One ruler in every
  city (0 to 1 in five equal classes; 0.2 is the app's own line for "green"), so two
  cities compare.
- **Surface temperature, hot season:** this pixel's mean land surface temperature in °C
  over the hot season. The ruler comes from this city's own values: it says hotter or
  cooler within the city, not against another city.
- **Built-up, hot season:** this pixel's mean built-up index (NDBI) over the hot season,
  on this city's own ruler.

True only if: a pixel with no clear reading is left unpainted, never filled; pixels are
drawn at their size, not smoothed; the legend shows the classes the map paints.

## Goals

- The three composites a project builds can be looked at on the Analysis map, with a
  legend and the pixel's value under the pointer.
- The layer panel groups layers by what they are about, not by how they were made.

## Not in this work

- The other bands of the files (albedo, the hot season's own NDVI, the counts of clear
  readings). The owner's call: three plain layers.
- Layers in report maps; layers under scenarios; a download of the file.
- One place that colours the city. The Indicators panel also colours it, one indicator
  at a time, and is drawn above every input layer. That stays as it is.

## Approaches

**Drawing.**

1. *The server sends the pixel values; the browser colours them.* Chosen. The files
   are small (Olomouc: 337 × 283 to 689 × 599 pixels; a London-size area at 30 m about
   1,700 × 1,700), so one request carries a whole layer. Classes, palette and legend
   then come from the kit every other map uses, which is the standing rule that
   visualisation choices live in the frontend, and the value under the pointer costs
   nothing. No new dependency on either side.
2. *The server sends a finished picture.* Least code, but the colours would be fixed in
   the backend, the legend written twice and there would be no value to read.
3. *A tile server library or a baked tile archive.* Made for rasters far larger than a
   city's. Rejected, so there is no library to choose.

**The panel.** Three versions were drawn for the owner.

1. A separate "Satellite layers" group with a choice of one. Rejected: it groups by how
   the data was made.
2. Themes, with round buttons for the layers that paint the whole city and tick boxes
   for the rest (ArcGIS's exclusive group, QGIS's mutually exclusive group, Leaflet's
   base layers). Rejected by the owner as confusing: two kinds of control in one list.
3. *Themes, every layer a tick box, layers stack.* Chosen: the one control the app
   already has, what Google Earth, QGIS and ArcGIS do by default, and nothing switches
   off by itself. A layer that paints the whole city and is hidden under another says
   so in its row.

## Design

**Backend.**

- `LayerStyle` and the manifest entry gain `theme` (`population`, `streets`,
  `destinations`, `green_space`, `urban_heat`, `reference`) and `surface` (the layer
  paints the whole city: Population and the three composites).
- Three registry entries with the `raster` transport the registry has always named:
  `ndvi_year` (band `ndvi`), `landsat_hot_season` (band `lst_c`), `s2_hot_season`
  (band `ndbi`), off by default. The manifest lists one only when its feature points to
  a file, and gives its `raster_url`, which names the file's key.
- `GET /projects/{id}/layers/{slug}/raster`: the band warped to the map's projection
  (nearest neighbour, so a pixel stays a pixel), as 16-bit integers in base64 with a
  scale, the no-data value, the size and the corners. Above 4 million pixels it is read
  coarser. The loaders and `ghsci/imagery` are not touched, so no project reruns.

**Frontend.**

- The panel groups by theme, in the order above; Region stays last without a heading.
  A theme with no layer is not shown. Every row is a tick box.
- Of the visible surfaces only the one ticked last is drawn. The others, and every
  surface while an indicator is shown above them, say "Covered by …" in their row,
  naming what the reader sees in its place: the indicator while one is shown, else
  the surface on top.
- A raster layer is drawn from its values on a canvas, classified by the choropleth
  kit with the reader's palette. Its row shows its legend while it is visible, and the
  pointer reads the pixel's value.
- Found in review, and built: the picture is added to the map by hand, so a basemap
  change keeps working (a canvas source cannot ride in a style); the mark it is placed
  before is mounted first in the map, so it is under the results too; the surface on top
  is remembered per project across reloads and new generations; a band with no value at
  all has no legend.
- A composite is off when the map first opens; the choice is kept per project as for
  the other layers.

## Tests

- Registry and manifest: themes on every layer; a raster entry only with a file; its
  address names the key.
- Route: values, size and corners of a known raster; no-data kept; the coarser read; a
  layer with no file is 404; an unknown `v` is not cached as immutable.
- Frontend: decoding and pixel lookup; the top surface and "Covered by"; panel groups;
  one journey with the accessibility audit.
