"""Which grid cells carry indicators: legacy GHSCI's 10 % rule.

Legacy summarises a grid cell only when at least a tenth of its planar area lies inside the
study region (``_12_aggregation``). A cell under that share still touches the region, so it
stays in the region's population and area (``population_border_cells``), but it has no grid
indicator and, having none, no weight in any regional figure: the regional rollups take the
cells that have a value. This module says which cells those are, and drops the rest from a
grid-cell indicator's output before it is stored, for every indicator at once, so a new
grid indicator follows the rule without knowing it exists.

The share is the cell's ``analysis_region_planar_fraction``, measured by the grid loader in
the CRS the grid was built in (``_raster_grid_membership``). A cell without it (added by a
scenario) falls back to its geodesic ``analysis_region_area_fraction``; a cell with neither is
kept, and the run says so, because dropping data on no information is the worse mistake.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import replace
from typing import Any

import numpy as np

from ghsci.indicators.idl import IndicatorResultBatch
from ghsci.storage.ids import ScenarioId
from ghsci.storage.interfaces.backend import ProjectBackend

_log = logging.getLogger("ghsci.indicators.analysed_cells")

PLANAR_FRACTION_ATTRIBUTE = "analysis_region_planar_fraction"
"""Same key as ``loaders.builtins._raster_grid_membership.PLANAR_FRACTION_ATTRIBUTE``
(pinned equal by a unit test): indicators do not import loaders."""

AREA_FRACTION_ATTRIBUTE = "analysis_region_area_fraction"


def analysed_cell_ids(
    backend: ProjectBackend, *, min_inside: float, scenario_id: ScenarioId | None
) -> frozenset[str]:
    """The ids (as text) of the grid cells with at least ``min_inside`` of their area
    inside the region. A cell with no share at all is kept: unknown is not small."""
    planar = backend.feature.list_current_feature_attribute(
        feature_type_slug="grid_cell",
        attribute_key=PLANAR_FRACTION_ATTRIBUTE,
        scenario_id=scenario_id,
    )
    area: dict[Any, float | None] | None = None
    members: set[str] = set()
    unknown = 0
    for cell_id, share in planar.items():
        if share is None:
            if area is None:
                area = dict(
                    backend.feature.list_current_feature_attribute(
                        feature_type_slug="grid_cell",
                        attribute_key=AREA_FRACTION_ATTRIBUTE,
                        scenario_id=scenario_id,
                    )
                )
            share = area.get(cell_id)
        if share is None:
            unknown += 1
            members.add(str(cell_id))
        elif share >= min_inside:
            members.add(str(cell_id))
    if unknown:
        _log.warning(
            "%d grid cells have neither %s nor %s: the share of each inside the region "
            "is unknown, so they are kept",
            unknown,
            PLANAR_FRACTION_ATTRIBUTE,
            AREA_FRACTION_ATTRIBUTE,
        )
    return frozenset(members)


def restrict_to_cells(output: Any, cell_ids: Collection[str]) -> Any:
    """``output`` (a columnar batch or a list of rows) without the rows of cells not in
    ``cell_ids``."""
    if isinstance(output, IndicatorResultBatch):
        keep = [i for i, fid in enumerate(output.feature_ids) if str(fid) in cell_ids]
        if len(keep) == len(output):
            return output
        index = np.asarray(keep, dtype=np.int64)

        def take(column: Any) -> Any:
            if isinstance(column, np.ndarray):
                return column[index]
            return [column[i] for i in keep]

        return replace(
            output,
            feature_ids=take(output.feature_ids),
            values=take(output.values),
            nulls=None if output.nulls is None else take(output.nulls),
        )
    return [row for row in output if str(row.feature_id) in cell_ids]


__all__ = ["analysed_cell_ids", "restrict_to_cells"]
