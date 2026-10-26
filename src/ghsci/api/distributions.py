"""Bounded numeric-distribution summaries shared by tiled API surfaces."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence

PERCENTILE_SAMPLE_SIZE = 101


def percentile_sample(
    values: list[float], stops: int = PERCENTILE_SAMPLE_SIZE
) -> list[float]:
    """Return evenly spaced R-7 quantiles, including both endpoints.

    The fixed-size sample is the API's tile-first classification contract: it is
    small regardless of city size and lets a client derive equal-interval,
    quantile, or natural-break scales without downloading every feature value.
    """
    if stops < 2:
        raise ValueError("percentile sample requires at least two stops")
    if not values:
        return []
    ordered = sorted(value for value in values if math.isfinite(value))
    if not ordered:
        return []
    if len(ordered) == 1:
        return [ordered[0]] * stops
    last = len(ordered) - 1
    out: list[float] = []
    for index in range(stops):
        position = (index / (stops - 1)) * last
        lower = int(position)
        upper = min(lower + 1, last)
        out.append(
            ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)
        )
    return out


def class_totals[K](
    values: Mapping[K, float],
    breaks: Sequence[float],
    weights: Mapping[K, float | None] | None = None,
) -> tuple[list[int], list[float] | None]:
    """Count the values in each class ``breaks`` divide them into, and sum their
    ``weights``: ``len(breaks) + 1`` classes, low to high.

    A value at a break is in the class above it, as a MapLibre ``step`` paints it,
    so the counts are those of the colours on the map. A value with no weight adds
    nothing to its class's sum; ``weights=None`` sums nothing.
    """
    cells = [0] * (len(breaks) + 1)
    sums = None if weights is None else [0.0] * (len(breaks) + 1)
    for key, value in values.items():
        index = bisect_right(breaks, value)
        cells[index] += 1
        if sums is not None and weights is not None:
            weight = weights.get(key)
            if weight is not None and math.isfinite(weight):
                sums[index] += weight
    return cells, sums


__all__ = ["PERCENTILE_SAMPLE_SIZE", "class_totals", "percentile_sample"]
