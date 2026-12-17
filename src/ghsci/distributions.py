"""Bounded numeric-distribution summaries for the API and the value rasters."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence

import numpy as np

PERCENTILE_SAMPLE_SIZE = 101


def percentile_sample(
    values: Sequence[float] | np.ndarray, stops: int = PERCENTILE_SAMPLE_SIZE
) -> list[float]:
    """Return evenly spaced R-7 quantiles, including both endpoints.

    The fixed-size sample is the API's tile-first classification contract: it is
    small regardless of city size and lets a client derive equal-interval,
    quantile, or natural-break scales without downloading every feature value.
    """
    if stops < 2:
        raise ValueError("percentile sample requires at least two stops")
    array = np.asarray(values, dtype=np.float64)
    finite = array[np.isfinite(array)]
    if finite.size == 0:
        return []
    # NumPy's default is R-7, and it keeps a tied value exact. ``statistics.quantiles``
    # weighs both neighbours, which rounds a tie a step off and makes the sample fall.
    sample: list[float] = np.quantile(finite, np.linspace(0, 1, stops)).tolist()
    return sample


def painted(value: float) -> float:
    """``value`` as the map compares it: the float32 its raster code is of."""
    return float(np.float32(value))


def class_totals[K](
    values: Mapping[K, float],
    breaks: Sequence[float],
    weights: Mapping[K, float | None] | None = None,
) -> tuple[list[int], list[float] | None]:
    """Count the values in each class ``breaks`` divide them into, and sum their
    ``weights``: ``len(breaks) + 1`` classes, low to high.

    Both are compared as ``painted``, and a value at a break is in the class above
    it, as on the map, so the counts are those of the map's colours. A value with no weight adds
    nothing to its class's sum; ``weights=None`` sums nothing.
    """
    cells = [0] * (len(breaks) + 1)
    sums = None if weights is None else [0.0] * (len(breaks) + 1)
    cuts = [painted(stop) for stop in breaks]
    for key, value in values.items():
        index = bisect_right(cuts, painted(value))
        cells[index] += 1
        if sums is not None and weights is not None:
            weight = weights.get(key)
            if weight is not None and math.isfinite(weight):
                sums[index] += weight
    return cells, sums


__all__ = ["PERCENTILE_SAMPLE_SIZE", "class_totals", "painted", "percentile_sample"]
