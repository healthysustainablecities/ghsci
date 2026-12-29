"""Legacy's heat index from its inputs, on legacy's two grids (ADR 0019;
heat's ``legacy_open`` route).

Layers in, per-cell results out: no file and no network. Every rule is the parity
study's replica of legacy's Earth Engine script (``lf_guhvi_x.py``):

- **Range.** An input's smallest and largest value over the lattice pixels whose centre
  is inside the simplified region; population density's, over the cells (``ranges``).
  Child dependency and the two deprivation components are scored on a fixed 0 to 100.
- **Score.** The value's place in its range, 0 to 100, times the cell's land share.
- **Sub-index.** The mean of its inputs' scores weighted by their masks, each clipped
  to the region (the smaller of the mask and the share inside). Where nobody lives
  the two age inputs score 0 inside the buffer.
- **Index.** The mean of the sub-indices a cell has.
- **Class.** Quintiles of the index on the lattice, weighted by how much of each pixel
  the simplified region covers; a cell is in the class above the last cut-off it passes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
import shapely

from ghsci.imagery.ee_emulation import Layer, Points, simplified
from ghsci.imagery.legacy_heat_inputs import on_lattice
from ghsci.spatial.geo import reproject_many

Values = npt.NDArray[np.float64]
Range = tuple[float, float]

_FIXED: Range = (0.0, 100.0)
_QUINTILES = (0.2, 0.4, 0.6, 0.8)
#: Values this near, relative to their size, are one value: the inputs pass through
#: 32-bit bands, whose rounding is about a tenth of this.
_ROUNDING = 1e-6
SUB_INDICES = ("hei", "hsi", "aci")


def _same(values: Values) -> Values:
    return values


def _reversed(values: Values) -> Values:
    return 1 - values


def _negated(values: Values) -> Values:
    return -values


@dataclass(frozen=True)
class Input:
    """One input of the index: how its value is turned before scoring, its fixed range
    if it has one, whether a place with nobody scores 0, and its sub-index."""

    key: str
    transform: Callable[[Values], Values]
    fixed: Range | None
    nobody_is_zero: bool
    sub_index: str


#: In legacy's order.
INPUTS = (
    Input("lst", _same, None, False, "hei"),
    Input("lsa", _reversed, None, False, "hsi"),
    Input("ndvi", _negated, None, False, "hsi"),
    Input("ndbi", _same, None, False, "hsi"),
    Input("lcz", _same, None, False, "hsi"),
    Input("popd", _same, None, False, "hsi"),
    Input("popv", _same, None, True, "hsi"),
    Input("cdr", _same, _FIXED, True, "aci"),
    Input("shdi", _same, _FIXED, False, "aci"),
    Input("imr", _same, _FIXED, False, "aci"),
)
#: Without every one of these there is no adaptive capability, and so no index: legacy
#: always has all three.
ADAPTIVE = tuple(item.key for item in INPUTS if item.sub_index == "aci")


@dataclass(frozen=True, eq=False)
class Index:
    """Legacy's results on its cells. ``cells`` holds each input's raw value under its
    key, ``hei``, ``hsi``, ``aci``, ``guhvi``, ``guhvi_class`` and ``land``; ``scores``
    each input's score. All are NaN where legacy has none and on a cell that does not
    touch the region. ``ranges`` is what each input was scored on, ``None`` for one
    with no range; ``quintiles`` the four cut-offs of the classes."""

    cells: dict[str, Values]
    scores: dict[str, Values]
    ranges: dict[str, Range | None]
    quintiles: tuple[float, float, float, float] | None


def covered(points: Points, geometry: Any) -> Values:
    """The share of each point's square inside ``geometry`` (in the points' CRS)."""
    squares = points.squares()
    inside = shapely.area(shapely.intersection(squares, geometry))
    return np.asarray(inside / points.res**2, np.float64)


def input_range(
    layer: Layer,
    counted: npt.NDArray[np.bool_],
    transform: Callable[[Values], Values] = _same,
) -> Range | None:
    """The smallest and largest transformed value of ``layer`` over the pixels that are
    ``counted``, have a mask above 0 and a finite value. ``None`` with no such pixel, or
    when they all hold one value, up to rounding: nothing can be scored on it."""
    values = transform(layer[0])
    chosen = values[counted & (layer[1] > 0) & np.isfinite(values)]
    if not chosen.size:
        return None
    return scorable(float(chosen.min()), float(chosen.max()))


def scorable(low: float | None, high: float | None) -> Range | None:
    """``(low, high)``, or ``None`` when either is missing or they are one value up to
    rounding: nothing can be scored on it."""
    if low is None or high is None:
        return None
    one_value = high - low <= _ROUNDING * max(abs(low), abs(high))
    return None if one_value else (low, high)


def score(values: Values, low: float, high: float, land: Values) -> Values:
    """``values`` on ``low`` to ``high`` as 0 to 100, scaled by ``land`` (percent) and
    clamped. NaN where the value is."""
    scaled = (values - low) / (high - low) * 100 * (land / 100)
    return np.asarray(np.clip(scaled, 0, 100), np.float64)


def masked_mean(parts: Sequence[Layer]) -> Layer:
    """Earth Engine's mean of several bands: weighted by their masks, a band with no
    value weighing nothing. The result's mask is 1 where any band weighs."""
    values = np.stack([part[0] for part in parts])
    weights = np.where(np.isfinite(values), np.stack([part[1] for part in parts]), 0.0)
    total = weights.sum(axis=0)
    weighted = (np.where(weights > 0, values, 0.0) * weights).sum(axis=0)
    mean = np.where(total > 0, weighted / np.where(total > 0, total, 1.0), np.nan)
    return mean, (total > 0).astype(np.float64)


def weighted_quantile(values: Values, weights: Values, q: float) -> float:
    """Earth Engine's weighted percentile: the first value, in ascending order, at
    which the cumulative weight reaches ``q`` of the total."""
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])
    at = min(int(np.searchsorted(cumulative, q * cumulative[-1])), values.size - 1)
    return float(values[order][at])


def classify(values: Values, quintiles: Sequence[float]) -> Values:
    """1 to 5: one more for each cut-off the value is above. NaN where the value is."""
    passed = np.sum([values > cut for cut in quintiles], axis=0)
    return np.where(np.isfinite(values), passed + 1.0, np.nan)


def _nothing(points: Points) -> Layer:
    return np.full(points.x.shape, np.nan), np.zeros(points.x.shape)


def index(
    layers: Mapping[str, Mapping[str, Layer]],
    grids: Mapping[str, Points],
    region: Any,
    buffer: Any,
    land: Values,
    *,
    ranges: Mapping[str, Range | None] | None = None,
    region_shares: Mapping[str, Values] | None = None,
) -> Index:
    """Legacy's index from ``layers[key][grid]``, for the keys of ``INPUTS`` the run
    has. ``grids`` are legacy's (``legacy_grid.grids``); ``region`` and ``buffer`` are
    in the cells' CRS; ``land`` is the cells' land share, 0 to 100.

    An input absent from ``layers``, or with no range, is left out of its sub-index.
    Without both deprivation components there is no adaptive capability, no index and
    no class. ``ranges`` replaces an input's lattice range; ``None`` there leaves the
    input unscored, as legacy does with a range of one value. ``region_shares``
    replaces a grid's exact share of each square inside the region: Earth Engine's
    clip mask, which approximates it (eight scanlines, 1/255 steps).
    """
    cells, lattice = grids["cells"], grids["lattice"]
    simple = simplified(region)
    region_deg, buffer_deg, simple_deg = reproject_many(
        [region, buffer, simple], src_crs=cells.crs, dst_crs=lattice.crs
    )
    in_region = {
        "cells": covered(cells, region),
        "lattice": covered(lattice, region_deg),
        **(region_shares or {}),
    }
    in_buffer = {
        "cells": covered(cells, buffer),
        "lattice": covered(lattice, buffer_deg),
    }
    counted = shapely.contains_xy(simple_deg, lattice.x, lattice.y)
    land_on = {"cells": land, "lattice": on_lattice(land, cells, lattice, 100.0)}
    touching = in_region["cells"] > 0

    scored: dict[str, dict[str, Layer]] = {}
    used: dict[str, Range | None] = {}
    out: dict[str, Values] = {}
    for item in INPUTS:
        if item.key not in layers:
            continue
        per_grid = layers[item.key]
        values, mask = per_grid["cells"]
        out[item.key] = np.where(in_region["cells"] * mask > 0, values, np.nan)
        if item.fixed:
            used[item.key] = item.fixed
        elif ranges is not None and item.key in ranges:
            used[item.key] = ranges[item.key]
        else:
            used[item.key] = input_range(per_grid["lattice"], counted, item.transform)
        found = used[item.key]
        if found is None:
            continue
        scored[item.key] = {}
        for name in grids:
            values, mask = per_grid[name]
            mask = np.minimum(mask, in_region[name])
            points = score(item.transform(values), *found, land_on[name])
            if item.nobody_is_zero:
                points, mask = np.where(mask > 0, points, 0.0), in_buffer[name]
            scored[item.key][name] = points, mask

    def clipped(layer: Layer, name: str) -> Layer:
        return layer[0], np.minimum(layer[1], in_region[name])

    def sub_index(key: str, name: str) -> Layer:
        parts = [
            scored[item.key][name]
            for item in INPUTS
            if item.sub_index == key and item.key in scored
        ]
        deprived = key != "aci" or all(k in scored for k in ADAPTIVE)
        if not parts or not deprived:
            return _nothing(grids[name])
        return clipped(masked_mean(parts), name)

    subs = {key: {name: sub_index(key, name) for name in grids} for key in SUB_INDICES}
    if all(key in scored for key in ADAPTIVE):
        whole = {
            name: masked_mean([subs[key][name] for key in SUB_INDICES])
            for name in grids
        }
    else:
        whole = {name: _nothing(points) for name, points in grids.items()}

    on_lat, mask_lat = whole["lattice"]
    weight = np.where(
        np.isfinite(on_lat),
        np.minimum(mask_lat * in_region["lattice"], covered(lattice, simple_deg)),
        0.0,
    )
    chosen = weight > 0
    quintiles: tuple[float, float, float, float] | None = None
    if chosen.any():
        p20, p40, p60, p80 = (
            weighted_quantile(on_lat[chosen], weight[chosen], q) for q in _QUINTILES
        )
        quintiles = (p20, p40, p60, p80)

    for key in SUB_INDICES:
        values, mask = subs[key]["cells"]
        out[key] = np.where(mask > 0, values, np.nan)
    out["guhvi"] = whole["cells"][0]
    out["guhvi_class"] = (
        np.full(cells.x.shape, np.nan)
        if quintiles is None
        else classify(out["guhvi"], quintiles)
    )
    out["land"] = np.asarray(land, np.float64)
    scores = {
        key: np.where(per_grid["cells"][1] > 0, per_grid["cells"][0], np.nan)
        for key, per_grid in scored.items()
    }
    for key in (i.key for i in INPUTS if i.key in used and i.key not in scored):
        scores[key] = np.full(cells.x.shape, np.nan)
    return Index(
        cells={key: np.where(touching, values, np.nan) for key, values in out.items()},
        scores={key: np.where(touching, v, np.nan) for key, v in scores.items()},
        ranges=used,
        quintiles=quintiles,
    )


__all__ = [
    "ADAPTIVE",
    "INPUTS",
    "SUB_INDICES",
    "Index",
    "Input",
    "classify",
    "covered",
    "index",
    "input_range",
    "masked_mean",
    "score",
    "scorable",
    "weighted_quantile",
]
