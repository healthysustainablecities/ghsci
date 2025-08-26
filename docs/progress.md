## Raster rendering via tiles (2025-08)

We moved from server-side raster→vector conversion to direct raster tiles in deck.gl.

Key changes:
- Backend
  - Added `/api/v1/tiles/{z}/{x}/{y}.webp?url=<COG_URL>&colormap=<name>&rescale=min,max` (server-side colorization, immutable cache).
  - Added `/api/v1/tiles/bounds?url=<COG_URL>` and `/api/v1/tiles/info?url=<COG_URL>`.
  - Mounted static COG hosting at `/api/v1/static/rasters` pointing to `settings.user.output_dir`.
  - GZip for small JSON and long-lived Cache-Control for static rasters.
  - Removed legacy vectorization endpoints.

- Outputs
  - Indicators now save Cloud-Optimized GeoTIFF (`.tif`, driver=COG, LZW) by default; fallback to GeoTIFF/NetCDF if needed.

- Frontend
  - `RasterMap.tsx` uses `TileLayer + BitmapLayer` with server-side colormap (default `viridis`) and a global percentile stretch (p2–p98) from `/tiles/info`.
  - Minimal UI for colormap and opacity.

Operational notes:
- COG URLs: `http://<api>/api/v1/static/rasters/<region>/indicators/<indicator>/job_<id>/<file>.tif`
- Tile template must include style params to maximize cache hits.

# Progress utilities

Simple progress indicators with smart backend selection:
- rich (preferred if installed)
- tqdm (fallback if installed)
- simple TTY text (final fallback)

No configuration needed; it picks the best available backend.

## Install (optional backends)

```bash
# To get rich
pip install rich

# Or, to get tqdm
pip install tqdm
```

## Counter (single task)

```python
from ghsci.utils.progress import counter

p = counter(total=100, desc="Processing", unit="item", enabled=True)
for i in range(100):
    # work...
    p.update(1, note=f"step {i}")

p.finish()
```

- Use `enabled=False` to disable output (e.g., tests/CI).
- `note` updates the description for that tick.

## Spinner (indeterminate)

```python
from ghsci.utils.progress import spinner

with spinner("Loading data"):
    # work...
    pass
```

## Multiple tasks (parallel-style display)

```python
from ghsci.utils.progress import multi

with multi() as mp:
    t1 = mp.add_task("download", total=5)
    t2 = mp.add_task("transform", total=3)

    for i in range(5):
        # work...
        t1.update(1, note=f"chunk {i}")

    for j in range(3):
        # work...
        t2.update(1, note=f"batch {j}")
```

## Behavior

- If `rich` is installed, you get rich progress bars/spinners.
- If `rich` is not installed but `tqdm` is, you get a tqdm bar.
- Otherwise, a simple TTY text progress is printed.
- In non-TTY environments (e.g., redirected output), a silent counter/spinner is used.
