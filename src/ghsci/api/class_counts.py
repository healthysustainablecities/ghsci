"""The squares and residents in each class of a classed map: what its legend shows.

One count for the stored grid results (``format=classes``) and the access views.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from fastapi import HTTPException, status

from ghsci.api.layers_service import choropleth_values
from ghsci.distributions import class_totals
from ghsci.spatial.layer_registry import LAYER_REGISTRY
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.backend import ProjectBackend

MAX_BREAKS = 24
"""The most a distribution chart asks for; a legend has at most nine classes."""


def checked_breaks(breaks: list[float]) -> list[float]:
    """The breaks of one classification, or 422: finite, strictly increasing and
    few. Anything else divides no map into classes."""
    if len(breaks) > MAX_BREAKS:
        detail = f"at most {MAX_BREAKS} breaks"
    elif not all(math.isfinite(b) for b in breaks) or any(
        later <= earlier for earlier, later in zip(breaks, breaks[1:], strict=False)
    ):
        detail = "breaks must be finite and strictly increasing"
    else:
        return breaks
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail
    )


def cell_class_counts(
    backend: ProjectBackend, values: Mapping[FeatureId, float], breaks: Sequence[float]
) -> tuple[list[int], list[float] | None]:
    """The squares of ``values`` in each class, and their residents (``None`` with no
    population): each square's whole population, as the Population map shows it, not
    the region-overlap weight a city figure uses."""
    people = choropleth_values(backend, LAYER_REGISTRY["population"])
    return class_totals(values, breaks, people or None)


__all__ = ["MAX_BREAKS", "cell_class_counts", "checked_breaks"]
