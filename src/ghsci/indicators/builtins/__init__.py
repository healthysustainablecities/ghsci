"""Builtin indicator kernels shipped with GHSCI.

Side-effect imports register each kernel via ``@indicator`` in the
global ``indicator_registry``. Importing this package eagerly
imports every builtin so they are available to the planner/worker
without callers needing to know module paths.

Per ``docs/architecture/M10_INDICATOR_DESIGN.md`` §4 the v1 catalog
is decomposed across:

- ``access_scores``          — Family 1 (8 sample-point access scores)
- ``density``                — Family 2 (2 sample-point) + 2-gc (2 grid-cell)
- ``composites``             — Family 3 (pt_any_score, daily_living, walkability_index)
- ``grid_aggregations``      — Family 4 (5 grid-cell aggregations) [slice 10.4d]
- ``city_aggregations``      — Family 5 (5 city-grain population-weighted) [slice 10.4d]
- ``population_per_sqkm``    — first canonical reference indicator (M5)
"""

# Import order matters only for clarity — all kernels register
# independently via @indicator. Family 1 must import before
# composites that reference it for slug consistency, but the
# registration itself is order-independent.
from ghsci.indicators.builtins import (  # noqa: F401  (side-effect imports)
    access_scores,
    access_scores_legacy,
    city_aggregations,
    city_aggregations_legacy,
    composites,
    composites_legacy,
    density,
    grid_aggregations,
    grid_aggregations_legacy,
)
from ghsci.indicators.builtins.population_per_sqkm import compute_population_per_sqkm

__all__ = ["compute_population_per_sqkm"]
