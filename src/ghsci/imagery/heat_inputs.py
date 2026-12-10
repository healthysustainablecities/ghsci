"""Heat's inputs besides the satellite layers, on legacy's two grids, per route.

Legacy's index reads the climate zone rank (``lcz``), the vulnerable share and the
child dependency ratio (``popv``, ``cdr``), the two deprivation components (``shdi``,
``imr``) and each cell's land share. They are cheap per run and their values sit on
heat's grids, so they are no stored layers: the heat loader gathers them here.

- ``legacy_open``: Zenodo's zone map through Earth Engine's mode pyramid, WorldPop's
  age structure (the project's countries), the operator's GRDI copy and OpenStreetMap's
  water polygons (``ghsci.imagery.legacy_heat_inputs``).

Each returns :class:`Inputs`. An input the run cannot read is absent from ``layers``,
never filled with NaN: the index leaves it out (``legacy_heat_index.index``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from ghsci.imagery import legacy_heat_inputs
from ghsci.imagery.ee_emulation import Layer, Points, simplified

Range = tuple[float, float]


@dataclass(frozen=True, eq=False)
class Inputs:
    """Per input key (``legacy_heat_index.INPUTS``'s), its layer on each grid
    (``cells``, ``lattice``); the cells' land share, 0 to 100; the ranges an input is
    scored on when the route computed them (``None``: the index computes them); and
    what the run read, for its details."""

    layers: dict[str, dict[str, Layer]]
    land: np.ndarray
    ranges: dict[str, Range | None] | None
    details: dict[str, Any]


def open_inputs(
    grids: dict[str, Points],
    region_m: Any,
    region_lon: float,
    *,
    ages: tuple[np.ndarray, dict[str, Any]] | None,
    grdi: dict[str, Path] | None,
    water: str,
) -> Inputs:
    """``legacy_open``'s inputs. ``ages`` are WorldPop's four age groups and their
    profile (``_age_structure.age_groups``), ``None`` where WorldPop covers nothing;
    ``grdi`` the verified files per component, ``None`` without the operator's copy;
    ``water`` the water polygons as GDAL reads them. ``region_m`` is in the cells'
    CRS; ``region_lon`` the region's centre longitude. Reads no network but the zone
    map."""
    from ghsci.loaders.builtins import _heat_population

    layers: dict[str, dict[str, Layer]] = {
        "lcz": legacy_heat_inputs.zone_rank(grids, region_lon)
    }
    if ages is not None:
        layers["popv"], layers["cdr"] = _heat_population.age_on(*ages, grids)
    if grdi is not None:
        layers |= legacy_heat_inputs.deprivation(grdi, grids)
    land = legacy_heat_inputs.land_share(
        water, grids["cells"], region_m, simplified(region_m)
    )
    return Inputs(
        layers=layers,
        land=land,
        ranges=None,
        details={
            "lcz": "zenodo",
            "ages": None if ages is None else "worldpop_r2025a",
            "grdi": grdi is not None,
            "land_share": "osm_water_polygons",
        },
    )


__all__ = ["Inputs", "open_inputs"]
