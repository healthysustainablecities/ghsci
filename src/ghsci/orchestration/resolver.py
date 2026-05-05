"""Resolve a project's snapshot into orchestrator arguments.

Per ``12_ORCHESTRATION.md`` "DAG construction (at apply time)": the
apply path picks a set of indicators from the snapshot's intent,
walks back to the loaders that produce their inputs, and prepares
``sources`` + ``params_by_role`` for each loader.

Slice-2 scope (matching the M5 acceptance ledger — population
vertical slice only):

- The indicator selection is the entire registered catalog (v1 has
  one indicator: ``population_per_sqkm``). Per-indicator selection
  via ``ApplyRequest.indicator_selection`` lands when the catalog
  carries more than one indicator.
- The loader chain is the topological closure of the indicator's
  inputs — for ``population_per_sqkm`` this is ``[RegionLoader,
  GridLoader, GhsPopLoader]``, resolved by ``build_apply_dag``.
- Feature types (``region``, ``grid_cell``) are upserted on demand
  by the resolver. Real catalog-driven types land when the
  feature-type registry expands.
- Data sources are auto-registered via
  ``SourceCatalogRepository.register_or_get_source`` keyed on the
  loader's ``integration_role``; ``SourceSelection.params`` from
  the project config carries loader-specific knobs (``source_path``,
  ``cell_size_deg``).
- ``params_by_role`` is built from ``ProjectConfig.region`` (bbox)
  + ``SourceSelection.params``.

Anything outside this v1 envelope (file/place region, custom OSM
source, GTFS feeds, scenario-overlay materialization knobs) raises
``UnresolvableConfigError`` so the API surface returns a 400 with
a clear "not yet supported" detail rather than silently erroring
mid-apply.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins.grid import GridLoader
from ghsci.loaders.builtins.population import GhsPopLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.settings.project_config import ProjectConfig
from ghsci.settings.region import RegionFromBounds
from ghsci.storage.errors import StorageError
from ghsci.storage.ids import DataSourceId


class UnresolvableConfigError(StorageError):
    """Raised when the project config can't be turned into an apply
    plan (e.g. file/place region, missing required params). v1's API
    surface maps this to RFC 9457 400 ``unresolvable_config``."""

    code = "unresolvable_config"


class ResolvedApplyArgs(BaseModel):
    """Output of ``resolve_apply_args``."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    loader_classes: list[type]
    indicator_slugs: list[str]
    sources: dict[str, DataSourceId]
    params_by_role: dict[str, dict[str, Any]]


_DEFAULT_CELL_SIZE_DEG = 0.1
"""Cell edge length used when the project config doesn't override.
0.1° ≈ 11 km at the equator. Conservative fallback that keeps
default-config applies finite even on city-scale bboxes; real
deployments override via ``sources.population.params.cell_size_deg``
(0.005° ≈ 555 m matches the GHS-POP 100 m raster's typical
aggregation unit). The architecture's "explicit grid config in
ProjectConfig" lands when v1.x adds metre-based cells in metric_crs."""

_CITATION_FALLBACK = {
    "title": "auto-registered",
    "attribution": "auto-registered",
    "license": "CC0-1.0",
    "citations": ["auto-registered"],
}


def resolve_apply_args(
    project_config: ProjectConfig,
    project_backend: Any,
) -> ResolvedApplyArgs:
    """Map a project config to orchestrator arguments.

    Side effects (idempotent — relies on each repository's
    register_or_get / upsert semantics):

    - Upserts ``feature_type`` rows for ``region`` and ``grid_cell``.
    - Registers ``data_source`` rows for the loader chain.
    """
    if not isinstance(project_config.region, RegionFromBounds):
        raise UnresolvableConfigError(
            "v1 apply only supports region: kind=bounds; "
            f"got kind={project_config.region.kind!r}. File/place regions "
            "land alongside the pyogrio + geocoder integration."
        )

    bbox = project_config.region.bbox
    pop_params = dict(project_config.sources.population.params)
    if "source_path" not in pop_params:
        raise UnresolvableConfigError(
            "v1 apply requires sources.population.params.source_path "
            "(local CSV); the HTTP-fetch raster path lands with the "
            "rasterio toolchain."
        )

    region_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )
    grid_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )

    region_src = project_backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        integration_role="urban_region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION_FALLBACK,
    )
    grid_src = project_backend.source_catalog.register_or_get_source(
        slot_name="grid_cells",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="grid",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION_FALLBACK,
    )
    pop_src = project_backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader=project_config.sources.population.loader,
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": project_config.sources.population.metadata.title
            if project_config.sources.population.metadata
            else "GHS-POP",
            "attribution": project_config.sources.population.metadata.attribution
            if project_config.sources.population.metadata
            else "© JRC",
            "license": project_config.sources.population.metadata.license
            if project_config.sources.population.metadata
            else "CC-BY-4.0",
            "citations": project_config.sources.population.metadata.citations
            if project_config.sources.population.metadata
            else ["GHS-POP"],
        },
    )

    cell_size_deg = float(pop_params.pop("cell_size_deg", _DEFAULT_CELL_SIZE_DEG))

    return ResolvedApplyArgs(
        loader_classes=[RegionLoader, GridLoader, GhsPopLoader],
        indicator_slugs=[s.slug for s in indicator_registry.all_specs()],
        sources={
            "region": region_src.id,
            "grid_cells": grid_src.id,
            "population": pop_src.id,
        },
        params_by_role={
            "region": {
                "bbox": bbox,
                "feature_type_id": str(region_ftype.id),
            },
            "grid_cells": {
                "cell_size_deg": cell_size_deg,
                "feature_type_id": str(grid_ftype.id),
            },
            "population": pop_params,
        },
    )
