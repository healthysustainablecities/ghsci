"""Builtin indicator kernels shipped with GHSCI.

Side-effect imports register each kernel via ``@indicator`` in the
global ``indicator_registry``. Importing this package eagerly
imports every builtin so they are available to the planner/worker
without callers needing to know module paths.

The catalog is organised one home per concept:

- ``destinations``           — the destination registry: every destination's key,
                               feature filter, copy and measures, declared once.
                               The access and count families are generated from it.
- ``accessibility``          — the routed producers: the distance to each
                               destination and the two neighbourhood densities (the
                               per-sample-point Dijkstra core)
- ``access_scores``          — the sample-point access score of each destination
- ``grid_accessibility``     — population-independent access at every AOI grid cell
                               (fused routing + scoring), plus the grid pt_any
- ``composites``             — sample-point pt_any, daily living, walkability, the
                               25-city walkability terms, and the reference flags
                               (``REFERENCE_FLAGS``)
- ``city_profile``           — area, population, point counts (``PointCount``) and
                               ratios (``Ratio``) at grid and region grain: the
                               legacy grid columns and city covariates, and the
                               destination counts and densities
- ``urban_heat``             — the heat vulnerability index, from ``UrbanHeatLoader``
- ``green_space``            — green cover of grid cells and the region, from the
                               greenness loader's NDVI
- ``_rollups``               — every grid_cell + region rollup (a coarser-grain
                               indicator = the finer grain aggregated up), one table
- ``custom_areas``           — the indicators of the user's own polygons, a grain
                               whose members come from geometry, not containment
- ``_spatial_ops``           — the shared spatial primitives (CRS, region, cell
                               polygons, point counting, areas), one copy each

There is ONE unified indicator set. Legacy/modern divergences (binary vs
soft-threshold access, sum vs weighted-mean daily-living, within-city vs
benchmark walkability, ×100 vs fraction, etc.) are expressed as **parameters**
on the surviving slugs whose **defaults reproduce the published GHSCI 1000-city
reporting methodology** (see the param models in ``_params.py`` /
``_accessibility_config.py``); modern methods are opt-in param values. The old
``*_legacy`` slug twins were deleted in the indicator-unification work.
"""

# Grid accessibility owns the published grid slugs that regional rollups
# consume, so register it before importing the rollup declaration table.
import ghsci.indicators.builtins.grid_accessibility  # noqa: F401

# All remaining kernels register independently via @indicator; registration
# does not require a dependency's slug to pre-exist.
from ghsci.indicators.builtins import (  # noqa: F401  (side-effect imports)
    _rollups,
    access_scores,
    accessibility,
    city_profile,
    composites,
    custom_areas,
    green_space,
    urban_heat,
)
