"""The colour classes of the report's maps: the web app's, so that a shade is the same
values on the Overview, on Analysis and in print (ADR 0032).

The breaks and class colours are the twins of ``svelte/src/lib/choropleth``, and
``position`` of ``benchmarkMark``: change both. ``tests/fixtures/class_breaks.json``
holds the breaks to the same answers. Outside
``ghsci.distributions``, whose code is part of the indicators' fingerprint.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Sequence

import numpy as np

from ghsci import colours
from ghsci.colours import CLASSES
from ghsci.distributions import painted, percentile_sample


def quantile_breaks(values: Sequence[float], classes: int = CLASSES) -> list[float]:
    """The breaks between ``classes`` groups of as many values each: fewer where they
    would coincide, none for a single value. A lowest value that fills a class by
    itself (the zeros of a sparse measure) is a class, and the rest share the others."""
    sample = _merge_noise(sorted(v for v in values if math.isfinite(v)))
    if not sample:
        return []
    above = bisect_right(sample, sample[0])
    if above >= len(sample) or above / len(sample) < 1 / classes:
        raw = _equal_count(sample, classes)
    else:
        raw = [sample[above], *_equal_count(sample[above:], classes - 1)]
    return _dedupe(raw, sample[0], sample[-1])


def equal_breaks(values: Sequence[float], classes: int = CLASSES) -> list[float]:
    """The breaks of ``classes`` equal bands from the lowest value to the highest."""
    sample = _merge_noise(sorted(v for v in values if math.isfinite(v)))
    if not sample:
        return []
    low, high = sample[0], sample[-1]
    step = (high - low) / classes
    return _dedupe([low + step * k for k in range(1, classes)], low, high)


def cell_breaks(values: Sequence[float]) -> list[float]:
    """The breaks the web maps give these cells: of the 101 percentiles their tiles
    are published with, float32 as the tiles are."""
    return quantile_breaks(percentile_sample(np.asarray(values, dtype=np.float32)))


def class_of(value: float, breaks: Sequence[float]) -> int:
    """The class ``value`` is painted in, from 0: at a break, the one above it."""
    return bisect_right([painted(at) for at in breaks], painted(value))


def class_colours(scale: str, count: int) -> list[str]:
    """The colours of ``count`` classes, lowest first: picked from the scale's five,
    both ends kept, or evenly along it when there are more. The web app picks from
    ``colours.CLASSES`` colours: with more than five, a map with fewer groups can
    differ by a shade from the web's, and with four, any map of four."""
    shades = colours.sample(scale, max(count, 5))
    if count <= 1:
        return [shades[-1]]
    last = len(shades) - 1
    return [shades[math.floor(i / (count - 1) * last + 0.5)] for i in range(count)]


def position(value: float, breaks: Sequence[float], low: float, high: float) -> float:
    """Where ``value`` is along a legend of equally wide classes, from 0 to their
    number: as far into its class as it is between that class's values, and at the
    legend's end when it is outside ``low`` to ``high``."""
    if value <= low:
        return 0.0
    if value >= high:
        return len(breaks) + 1.0
    edges = [low, *breaks, high]
    index = min(bisect_right(breaks, value), len(breaks))
    return index + (value - edges[index]) / (edges[index + 1] - edges[index])


def _equal_count(ordered: Sequence[float], classes: int) -> list[float]:
    stops = [k / classes for k in range(1, classes)]
    return [float(q) for q in np.quantile(ordered, stops)]


def _merge_noise(ordered: list[float]) -> list[float]:
    merged: list[float] = []
    for value in ordered:
        first = merged[-1] if merged else value
        near = abs(value - first) <= 1e-6 * max(abs(value), abs(first))
        merged.append(first if near else value)
    return merged


def _dedupe(raw: Sequence[float], low: float, high: float) -> list[float]:
    kept: list[float] = []
    for at in sorted(raw):
        if low < at <= high and (not kept or at - kept[-1] > abs(at) / 1000):
            kept.append(at)
    return kept


__all__ = [
    "cell_breaks",
    "class_colours",
    "class_of",
    "equal_breaks",
    "position",
    "quantile_breaks",
]
