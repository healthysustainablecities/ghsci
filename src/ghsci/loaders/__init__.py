"""Loader subsystem.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract":

- A **loader** is a unit of code that produces canonical features or
  observations. External fetching is one kind of first step; reading
  upstream loaders' outputs is another.
- Loaders are typed Pydantic-modelled units, registered via the
  ``@source_loader`` decorator into the process-global
  ``loader_registry``. ``catalog.data_source`` rows are registered
  separately at apply time (via the project backend's
  ``source_catalog`` repository) when a source is first selected.
- The loader DAG runner resolves dependencies via ``upstream_loaders``
  (required) and ``optional_upstream_loaders`` (read when the project has
  them; ``upstream_roles`` is the rule) and runs steps in topological order.

This module is the public surface; internal organization:

- ``decorator`` — ``@source_loader`` decorator + ``LoaderSpec`` Pydantic.
- ``registry`` — process-global ``LoaderRegistry``.
- ``types`` — ``RawAsset``, ``StandardizedAsset``, ``CuratedWriteBatch``,
  ``LoaderContext``, ``ExpectationSet`` base.
- ``runner`` / ``dag`` — the loader DAG runner + topological ordering.
- ``builtins`` — the 8 concrete loaders (``RegionLoader``,
  ``RasterGridLoader``, ``NetworkLoader``, ``OsmLoader``,
  ``GtfsLoader``, ``OpenSpaceLoader``, ``PoiLoader``, ``SamplePointLoader``),
  eagerly registered on import. (The accessibility Dijkstra is no longer a
  loader — it runs as scalar ``direct`` indicators.)
"""

# Eagerly register every builtin loader. Importing this side-effect
# package puts each builtin in ``loader_registry`` so the runner
# can resolve them by integration_role without callers needing to
# know the import path.
from ghsci.loaders import builtins as _builtins  # noqa: E402, F401
from ghsci.loaders.dag import topological_order, upstream_roles
from ghsci.loaders.decorator import LoaderSpec, source_loader
from ghsci.loaders.pins import SourcePinUnavailable, pinned_sources_for, step_identity
from ghsci.loaders.registry import LoaderRegistry, loader_registry
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.runner import LoaderRunner
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    RawAsset,
    StandardizedAsset,
)

__all__ = [
    "CuratedWriteBatch",
    "ExpectationSet",
    "LoaderContext",
    "LoaderRegistry",
    "LoaderRunResult",
    "LoaderRunner",
    "LoaderSpec",
    "RawAsset",
    "SourcePinUnavailable",
    "StandardizedAsset",
    "loader_registry",
    "pinned_sources_for",
    "source_loader",
    "step_identity",
    "topological_order",
    "upstream_roles",
]
