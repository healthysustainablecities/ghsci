"""Bounded numeric-distribution summaries shared by tiled API surfaces."""

from __future__ import annotations

import math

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


__all__ = ["PERCENTILE_SAMPLE_SIZE", "percentile_sample"]
