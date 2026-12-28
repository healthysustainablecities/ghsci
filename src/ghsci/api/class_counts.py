"""The squares and residents in each class of a classed map: what its legend shows,
and the reporting scope they are counted in.

One count for the stored grid results (``format=classes``) and the access views.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from uuid import UUID

from fastapi import HTTPException, Request, status

from ghsci.api.dependencies import get_control_plane
from ghsci.api.layers_service import choropleth_values
from ghsci.api.map_generation import resolve_current_map_generation
from ghsci.distributions import class_totals
from ghsci.spatial.layer_registry import LAYER_REGISTRY
from ghsci.spatial.reporting_scope import reporting_scope_feature_ids
from ghsci.storage.ids import FeatureId, ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend

MAX_BREAKS = 24
"""The most a distribution chart asks for; a legend has at most nine classes."""


def unprocessable(detail: str) -> HTTPException:
    """The 422 for a query the results cannot answer as asked."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail
    )


def checked_breaks(breaks: list[float]) -> list[float]:
    """The breaks of one classification, or 422: finite, strictly increasing and
    few. Anything else divides no map into classes."""
    if len(breaks) > MAX_BREAKS:
        raise unprocessable(f"at most {MAX_BREAKS} breaks")
    if not all(math.isfinite(b) for b in breaks) or any(
        later <= earlier for earlier, later in zip(breaks, breaks[1:], strict=False)
    ):
        raise unprocessable("breaks must be finite and strictly increasing")
    return breaks


def reporting_scope(
    request: Request,
    project_id: UUID,
    project_backend: ProjectBackend,
    grain: str,
) -> set[FeatureId] | None:
    """``reporting_scope_feature_ids``, memoized per built map generation.

    The scope is a pure function of (project, grain, published features) and does
    NOT depend on the indicator — yet it was recomputed on every read, once per
    metric the user clicks, under the global DuckDB lock.

    Two layers fix that, and both are needed. The scope read itself is now a
    single id-only, type-filtered closure query (see
    ``reporting_scope_feature_ids``); before that it materialized every feature
    of the grain plus a row per closure node, which at eight concurrent readers
    (``db_max_concurrent_execution``) meant gigabytes of churn and turned a
    seven-second read into a multi-minute one. Memoizing on top keeps even that
    cheap read off the repeat path.

    Note the cache is populated AFTER the computation, so concurrent cold
    readers all miss and all compute. That stampede is tolerable only because
    the computation is now small; if this read ever grows again, it needs a
    lock, not just a cache.

    Keyed by the map generation: exactly the identity that changes when published
    features change, and already what keys the tile cache. One entry per
    (project, grain), so a new generation replaces its predecessor instead of
    accumulating — the cache is bounded by the project count, not by uptime.

    Nothing is memoized before a first build (``generation is None``): with no
    published generation there is no identity to invalidate against, and features
    may still be arriving.
    """
    generation = resolve_current_map_generation(
        get_control_plane(request), ProjectId(project_id)
    )
    if generation is None:
        return reporting_scope_feature_ids(project_backend, grain)

    cache: dict[tuple[str, str], tuple[str, set[FeatureId] | None]] = (
        request.app.state.reporting_scope_cache
    )
    key = (str(project_id), grain)
    cached = cache.get(key)
    if cached is not None and cached[0] == generation.version:
        return cached[1]
    scope = reporting_scope_feature_ids(project_backend, grain)
    cache[key] = (generation.version, scope)
    return scope


def cell_class_counts(
    backend: ProjectBackend, values: Mapping[FeatureId, float], breaks: Sequence[float]
) -> tuple[list[int], list[float] | None]:
    """The squares of ``values`` in each class, and their residents (``None`` with no
    population): each square's whole population, as the Population map shows it, not
    the region-overlap weight a city figure uses."""
    people = choropleth_values(backend, LAYER_REGISTRY["population"])
    return class_totals(values, breaks, people or None)


__all__ = [
    "MAX_BREAKS",
    "cell_class_counts",
    "checked_breaks",
    "reporting_scope",
    "unprocessable",
]
