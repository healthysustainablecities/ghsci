"""Builtin indicator kernels shipped with GHSCI.

Side-effect imports register each kernel via ``@indicator`` in the
global ``indicator_registry``. Importing this package eagerly
imports every builtin so they are available to the planner/worker
without callers needing to know module paths.

Per ``docs/architecture/M10_INDICATOR_DESIGN.md`` §4 the v1 catalog
is decomposed across:

- ``accessibility``          — distance + density producers (10 scalar `direct`
                               metrics; the per-sample-point Dijkstra core that
                               used to live in the AccessibilityLoader)
- ``access_scores``          — Family 1 (8 sample-point access scores)
- ``density``                — Family 2-gc (2 grid-cell roll-ups)
- ``composites``             — Family 3 (pt_any_score, daily_living, walkability_index)
- ``grid_aggregations``      — Family 4 (grid-cell aggregations) [slice 10.4d]
- ``city_aggregations``      — Family 5 (city-grain population-weighted) [slice 10.4d]
- ``covariates``             — region-grain reporting covariates (pop / intersection
                               density + counts)
- ``population_per_sqkm``    — first canonical reference indicator (M5)

There is ONE unified indicator set. Legacy/modern divergences (binary vs
soft-threshold access, sum vs weighted-mean daily-living, within-city vs
benchmark walkability, ×100 vs fraction, etc.) are expressed as **parameters**
on the surviving slugs whose **defaults reproduce the published GHSCI 1000-city
reporting methodology** (see the param models in ``_params.py`` /
``_accessibility_config.py``); modern methods are opt-in param values. The old
``*_legacy`` slug twins were deleted in the indicator-unification work.
"""

# Import order matters only for clarity — all kernels register
# independently via @indicator. Family 1 must import before
# composites that reference it for slug consistency, but the
# registration itself is order-independent.
from ghsci.indicators.builtins import (  # noqa: F401  (side-effect imports)
    access_scores,
    accessibility,
    city_aggregations,
    composites,
    covariates,
    density,
    grid_aggregations,
)
from ghsci.indicators.builtins.population_per_sqkm import compute_population_per_sqkm

__all__ = ["compute_population_per_sqkm"]
