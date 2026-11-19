"""Per-pixel composites of satellite scenes, built one scene at a time.

A composite never holds a scene longer than it takes to add it: each scene adds its
usable pixels to a running sum and count, and the mean is read at the end. That is the
published LPUGS composite (the annual mean NDVI of every clear observation), and it keeps
memory at 12 bytes per output pixel whatever the number of scenes.

Sentinel-2 L2A scene classification (SCL) decides which pixels are usable. The
reviewed default masks the classes ``SCL_EXCLUDED`` (ADR 0019): no data (0),
saturated or defective (1), cloud shadow (3), cloud of medium (8) or high (9)
probability, and thin cirrus (10). Legacy's QA60 mask is ``ghsci.imagery.legacy_ee``'s.
"""

from __future__ import annotations

import concurrent.futures as cf
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt
import rasterio

from ghsci._abort import raise_if_aborted

if TYPE_CHECKING:
    from ghsci.imagery.read import Grid

#: SCL classes that are not a clear observation of the ground.
SCL_EXCLUDED: frozenset[int] = frozenset({0, 1, 3, 8, 9, 10})

#: Passes read at once unless a caller has measured more.
DEFAULT_READS = 6
#: The three figures below split what a pass holds, per pixel, in bytes. Measured on
#: 2026-11-18 at 40 m, one pass at a time, a pass being read held 73 to 75 with one
#: layer and 87 to 92 with two (Las Palmas, Tallinn, London's bounding box). Left out,
#: together under one pass's worth: what the reader keeps for the build (up to 21) and
#: the composite's own sums (12 for each layer).
#: What a pass holds while it is read, whatever its layers.
_BYTES_PER_PIXEL = 58
#: What each layer adds while the pass is read.
_LAYER_BYTES_PER_PIXEL = 17
#: What a pass read and waiting to be added holds, per pixel and layer: its values
#: (float64) and which are usable.
_WAITING_BYTES_PER_PIXEL = 9
_READ_MEMORY_BYTES = 8 * 1024**3

#: One scene as a composite takes it: per layer, the values and which are usable.
Layers = Sequence[tuple[npt.NDArray[np.floating], npt.NDArray[np.bool_]]]


def _concurrent_reads(pixels: int, reads: int, layers: int = 1) -> int:
    """``reads`` passes at once on a grid of ``pixels``, fewer when they would not fit
    with as many more read and waiting to be added: with one layer, 32 up to about
    320 km² at 10 m and 5,100 km² at 40 m; with two, 3,900 km² at 40 m."""
    each = (
        _BYTES_PER_PIXEL + (_LAYER_BYTES_PER_PIXEL + _WAITING_BYTES_PER_PIXEL) * layers
    ) * pixels
    return max(1, min(reads, _READ_MEMORY_BYTES // each))


def reflectance(
    item: dict[str, Any], asset: str, dn: npt.NDArray[Any]
) -> npt.NDArray[np.float64]:
    """Digital numbers as reflectance, by the STAC asset's own scale and offset."""
    band = item["assets"][asset].get("raster:bands", [{}])[0]
    return dn * float(band.get("scale", 1e-4)) + float(band.get("offset", 0.0))


def clear_pixels(
    scl: npt.NDArray[np.integer], excluded: frozenset[int] = SCL_EXCLUDED
) -> npt.NDArray[np.bool_]:
    """True where the scene classification (a class is 0 to 255) is not in
    ``excluded``. Looked up in a table: a byte a pixel and no more, where ``np.isin``
    takes eleven, and a pass masks its tiles together."""
    clear = np.ones(256, bool)
    clear[list(excluded)] = False
    # indexed, not np.take: that one widens the classes to 8 bytes each on the way
    mask: npt.NDArray[np.bool_] = clear[scl]
    return mask


def normalised_difference(
    a: npt.NDArray[np.floating], b: npt.NDArray[np.floating]
) -> npt.NDArray[np.float64]:
    """``(a - b) / (a + b)``, NaN where it is undefined or outside [-1, 1].

    For NDVI ``a`` is near infrared and ``b`` red, both as reflectance. Outside
    [-1, 1] means a negative reflectance (an offset band over a dark pixel), which
    is not an observation.
    """
    a64, b64 = np.asarray(a, np.float64), np.asarray(b, np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        v = (a64 - b64) / (a64 + b64)
    return np.where(np.isfinite(v) & (v >= -1.0) & (v <= 1.0), v, np.nan)


class MeanComposite:
    """The per-pixel mean of every value added where it was usable."""

    def __init__(self, shape: tuple[int, int]) -> None:
        self._sum = np.zeros(shape, np.float64)
        self._count = np.zeros(shape, np.int32)
        self.scenes_used = 0

    def add(
        self, values: npt.NDArray[np.floating], usable: npt.NDArray[np.bool_]
    ) -> None:
        """Add one scene. Pixels that are not ``usable`` or not finite are skipped."""
        ok = usable & np.isfinite(values)
        if not ok.any():
            return
        self._sum[ok] += values[ok]
        self._count[ok] += 1
        self.scenes_used += 1

    @property
    def count(self) -> npt.NDArray[np.int32]:
        """Observations per pixel."""
        return self._count

    def mean(self) -> npt.NDArray[np.float32]:
        """The mean per pixel, NaN where no scene contributed."""
        with np.errstate(invalid="ignore", divide="ignore"):
            m = self._sum / self._count
        return np.where(self._count > 0, m, np.nan).astype(np.float32)


def build_composite[T](
    items: Sequence[T],
    grid: Grid,
    scene: Callable[[T], Layers | None],
    out: Path,
    *,
    layers: int = 1,
    extent: npt.NDArray[np.bool_] | None = None,
    reads: int = DEFAULT_READS,
) -> int:
    """The mean of each of ``scene``'s layers over ``items``, within ``extent`` when
    given, as a GeoTIFF at ``out``: a band per layer, then each layer's observation
    count. Up to ``reads`` items are read at once. Returns how many added a usable
    pixel."""

    composites = [MeanComposite(grid.shape) for _ in range(layers)]

    def add(reading: cf.Future[Layers | None]) -> None:
        # asked here, by the thread the run's probe is bound to: the pool's threads
        # do not see it
        raise_if_aborted()
        try:
            result = reading.result()
        finally:
            # a failed pass holds this frame through its traceback: let go of it, or
            # each keeps the other, and all the build holds, until a collection
            del reading
        if result is not None:
            for composite, (values, usable) in zip(composites, result, strict=True):
                composite.add(values, usable)

    window = _concurrent_reads(grid.width * grid.height, reads, layers)
    with cf.ThreadPoolExecutor(window) as pool:
        # added in order, so the float sums are the same every run. As many passes may
        # be read and waiting as are being read: a slow pass does not stop the ones
        # behind it, and no more than that pile up in memory
        reading: deque[cf.Future[Layers | None]] = deque()
        try:
            for item in items:
                reading.append(pool.submit(scene, item))
                if len(reading) == 2 * window:
                    add(reading.popleft())
            while reading:
                add(reading.popleft())
        except BaseException:
            # no pass is started for a composite that will not be written
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    means = [composite.mean() for composite in composites]
    counts = [composite.count.astype(np.float32) for composite in composites]
    if extent is not None:
        means = [np.where(extent, mean, np.nan) for mean in means]
        counts = [np.where(extent, count, 0) for count in counts]
    with rasterio.open(out, "w", **grid.profile(2 * layers, "float32", np.nan)) as dst:
        dst.write(np.stack(means + counts))
    return max(composite.scenes_used for composite in composites)
