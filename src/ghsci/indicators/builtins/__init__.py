"""Builtin indicator kernels shipped with GHSCI.

Side-effect imports register each kernel via ``@indicator`` in the
global ``indicator_registry``. Importing this package eagerly imports
every builtin so they are available to the planner/worker without
callers needing to know module paths.
"""

from ghsci.indicators.builtins.population_per_sqkm import compute_population_per_sqkm

__all__ = ["compute_population_per_sqkm"]
