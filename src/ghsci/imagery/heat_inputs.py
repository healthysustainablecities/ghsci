"""Heat's inputs besides the satellite layers, on legacy's two grids, per route.

Legacy's index reads the climate zone rank (``lcz``), the vulnerable share and the
child dependency ratio (``popv``, ``cdr``), the two deprivation components (``shdi``,
``imr``) and each cell's land share. They are cheap per run and their values sit on
heat's grids, so they are no stored layers: the heat loader gathers them here.

- ``legacy_open``: Zenodo's zone map through Earth Engine's mode pyramid, WorldPop's
  age structure (the project's countries), the operator's GRDI copy and OpenStreetMap's
  water polygons (``ghsci.imagery.legacy_heat_inputs``).
- ``legacy_ee``: legacy's Earth Engine recipes (``ghsci.imagery.heat_ee``), exported
  unclipped onto the same grids; the inputs' ranges from Earth Engine in one request.

Each returns :class:`Inputs`. An input the run cannot read is absent from ``layers``,
never filled with NaN: the index leaves it out (``legacy_heat_index.index``).
"""

from __future__ import annotations

import json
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
    scored on when the route computed them (``None``: the index computes them); what
    the run read, for its details; and per grid Earth Engine's share of each square
    inside the region when the route has it (``None``: the exact share)."""

    layers: dict[str, dict[str, Layer]]
    land: np.ndarray
    ranges: dict[str, Range | None] | None
    details: dict[str, Any]
    region_shares: dict[str, np.ndarray] | None = None


def open_inputs(
    grids: dict[str, Points],
    region_m: Any,
    region_lon: float,
    *,
    ages: tuple[np.ndarray, dict[str, Any]] | None,
    grdi: dict[str, Path] | None,
    water: str,
) -> Inputs:
    """``legacy_open``'s inputs. ``ages`` are WorldPop's four age groups, its total and their
    profile (``_age_structure.age_groups``), ``None`` where WorldPop covers nothing;
    ``grdi`` the verified files per component, ``None`` without the operator's copy;
    ``water`` the water polygons as GDAL reads them. ``region_m`` is in the cells'
    CRS; ``region_lon`` the region's centre longitude. Reads no network but the zone
    map."""
    layers: dict[str, dict[str, Layer]] = {
        "lcz": legacy_heat_inputs.zone_rank(grids, region_lon)
    }
    if ages is not None:
        layers["popv"], layers["cdr"] = legacy_heat_inputs.ages(*ages, grids)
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


def ee_inputs(
    g: Any,
    ids: dict[str, list[str]],
    points: dict[str, Points],
    region_m: Any,
    dest: Path,
    *,
    window: tuple[str, str],
    scale_m: float,
) -> Inputs:
    """``legacy_ee``'s inputs: Earth Engine's exports on legacy's grids (``points``),
    the land share from legacy's coastline polygons (written to ``dest``) and the
    inputs' ranges from Earth Engine. ``g`` are ``heat_ee.geometries``; ``ids`` the
    pinned images of the composites' collections and of ``lcz`` and ``worldpop``."""
    from ghsci.imagery import heat_ee, legacy_grid

    grids = {name: legacy_grid.grid_of(p) for name, p in points.items()}
    bands = heat_ee.inputs(ids, grids, dest, g.region)
    layers = legacy_grid.read_files(bands, {n: dest / f"{n}.tif" for n in grids})
    shares = {name: mask for name, (_, mask) in layers.pop("region").items()}
    water = dest / "water.geojson"
    water.write_text(json.dumps(heat_ee.water(g)))
    land = legacy_heat_inputs.land_share(
        water, points["cells"], region_m, simplified(region_m)
    )
    return Inputs(
        layers=layers,
        land=land,
        ranges=heat_ee.ranges(window, g, ids, scale_m),
        details={
            "lcz": "earth_engine",
            "ages": "worldpop_gp_100m",
            "grdi": True,
            "land_share": "guhvi_coastlines",
        },
        region_shares=shares,
    )


__all__ = ["Inputs", "ee_inputs", "open_inputs"]
