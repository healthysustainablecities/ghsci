"""Loader subsystem.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract":

- A **loader** is a unit of code that produces canonical features or
  observations. External fetching is one kind of first step; reading
  upstream loaders' outputs is another.
- Loaders are typed Pydantic-modelled units, registered via the
  ``@source_loader`` decorator. The catalog sync algorithm
  (``LoaderRegistry.sync_to_catalog``) projects every registered
  loader into ``catalog.data_source`` rows on first apply.
- The loader DAG runner resolves dependencies via ``upstream_loaders``
  and runs steps in topological order.

This module is the public surface; internal organization:

- ``decorator`` — ``@source_loader`` decorator + ``LoaderSpec`` Pydantic.
- ``registry`` — process-global ``LoaderRegistry``.
- ``types`` — ``RawAsset``, ``StandardizedAsset``, ``CuratedWriteBatch``,
  ``LoaderContext``, ``ExpectationSet`` base.

M5 slice 1 ships the decorator + registry + types. Concrete loaders
(``RegionLoader``, ``GridLoader``, ``GhsPopLoader``) and the loader DAG
runner land in subsequent slices.
"""

from ghsci.loaders.dag import topological_order
from ghsci.loaders.decorator import LoaderSpec, source_loader
from ghsci.loaders.registry import LoaderRegistry, loader_registry
from ghsci.loaders.runner import LoaderRunner, LoaderRunResult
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
    "StandardizedAsset",
    "loader_registry",
    "source_loader",
    "topological_order",
]
