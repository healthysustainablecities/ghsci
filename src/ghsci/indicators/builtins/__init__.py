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
- ``grid_aggregations``      — Family 4 (5 grid-cell aggregations) [slice 10.4d]
- ``city_aggregations``      — Family 5 (5 city-grain population-weighted) [slice 10.4d]
- ``population_per_sqkm``    — first canonical reference indicator (M5)

The ``*_legacy`` modules (``access_scores_legacy`` etc.) register ``__legacy``
slug variants that reproduce the GHSCI v0 formulas BYTE-FOR-BYTE for
reproducibility — verified by 19/19 parity tests against the Las Palmas
reference checkout. They are a deliberate parity **contract**, not accidental
duplication: under the architecture's "different formula → different slug" /
no-backward-compat rule they coexist with the modern slugs and are **never
unified**. New analyses use the modern slugs; studies needing v0-identical
output select the ``__legacy`` ones.
"""

# Import order matters only for clarity — all kernels register
# independently via @indicator. Family 1 must import before
# composites that reference it for slug consistency, but the
# registration itself is order-independent.
from ghsci.indicators.builtins import (  # noqa: F401  (side-effect imports)
    access_scores,
    access_scores_legacy,
    accessibility,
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
