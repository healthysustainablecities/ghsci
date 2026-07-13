"""Application-layer scenario services.

``ScenarioRepository`` is generic: it appends validated deltas and knows nothing about
what any particular feature type *means*. Anything that has to understand a domain —
that a ``grid_cell`` carries population, that population is extensive, that a cell's
share of the analysis region has to be derived from geometry — belongs here, above
storage.
"""

from ghsci.scenarios.grid_cell import GridCellScenarioService

__all__ = ["GridCellScenarioService"]
