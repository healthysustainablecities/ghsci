"""Per-pixel composites of satellite scenes, built one scene at a time.

A composite never holds more than one scene: each scene adds its usable pixels to a
running sum and count, and the mean is read at the end. That is the published LPUGS
composite (the annual mean NDVI of every clear observation), and it keeps memory at
12 bytes per output pixel whatever the number of scenes.

Sentinel-2 L2A scene classification (SCL) decides which pixels are usable. The
reviewed default masks the classes ``SCL_EXCLUDED`` (ADR 0019): no data (0),
saturated or defective (1), cloud shadow (3), cloud of medium (8) or high (9)
probability, and thin cirrus (10). Legacy's QA60 mask is ``ghsci.imagery.legacy_ee``'s.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt

#: SCL classes that are not a clear observation of the ground.
SCL_EXCLUDED: frozenset[int] = frozenset({0, 1, 3, 8, 9, 10})


def reflectance(
    item: dict[str, Any], asset: str, dn: npt.NDArray[Any]
) -> npt.NDArray[np.float64]:
    """Digital numbers as reflectance, by the STAC asset's own scale and offset."""
    band = item["assets"][asset].get("raster:bands", [{}])[0]
    return dn * float(band.get("scale", 1e-4)) + float(band.get("offset", 0.0))


def clear_pixels(
    scl: npt.NDArray[np.integer], excluded: frozenset[int] = SCL_EXCLUDED
) -> npt.NDArray[np.bool_]:
    """True where the scene classification is not in ``excluded``."""
    return ~np.isin(scl, list(excluded))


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
