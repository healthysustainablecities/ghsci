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


def _validate_sandboxed_source_path(
    source_path: Any,
    *,
    uploads_dir: Any,
    max_size_bytes: int | None,
) -> str:
    """Validate ``source_path`` under the operator-controlled
    ``uploads_dir`` allowlist. Returns the **canonicalized** path
    string so callers can replace the request's value with one that
    can't be redirected by a later symlink swap (Codex M6 review
    #12 caught the TOCTOU: validate then read the original path
    let an attacker swap symlinks between check and use).

    Raises ``UnresolvableConfigError`` on:
    - Path containing any symlink (in the candidate or anywhere on
      the path to it). Symlinks are refused outright; the
      operator-controlled uploads_dir is the only sanctioned root,
      and binding through symlinks creates a TOCTOU surface that's
      hard to seal without file-handle plumbing.
    - Resolved path outside ``uploads_dir`` (parent traversal,
      absolute elsewhere).
    - File missing.
    - File size > ``max_size_bytes``.

    Pure validation — does NOT read file contents. Called from
    ``resolve_apply_args`` BEFORE the orchestrator opens any run
    so a bad path returns 4xx without DB mutation."""
    from pathlib import Path as _Path

    root = _Path(uploads_dir).resolve(strict=False)
    candidate = _Path(source_path)

    # Refuse symlinks anywhere on the candidate path. ``is_symlink``
    # checks just the leaf; walk the parents too to catch
    # ``uploads_dir/symlink_subdir/file.csv``-style escapes.
    for component in [candidate] + list(candidate.parents):
        try:
            if component.exists() and component.is_symlink():
                raise UnresolvableConfigError(
                    f"sources.population.params.source_path {source_path!r} "
                    f"traverses a symlink at {component!s}; symlinks are "
                    "rejected by the uploads sandbox to close the "
                    "validate-vs-read TOCTOU window."
                )
        except OSError as exc:
            raise UnresolvableConfigError(
                f"could not stat {component!s}: {exc}"
            ) from exc

    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise UnresolvableConfigError(
            f"sources.population.params.source_path {source_path!r} does not exist"
        ) from exc
    except OSError as exc:
        raise UnresolvableConfigError(
            f"sources.population.params.source_path {source_path!r} "
            f"could not be resolved: {exc}"
        ) from exc

    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise UnresolvableConfigError(
            f"sources.population.params.source_path resolves to "
            f"{resolved!s} which is outside the configured uploads "
            f"directory ({root!s}). Place the file under the uploads "
            f"directory or set DeploymentConfig.storage.uploads_dir "
            f"to a parent."
        ) from exc

    if max_size_bytes is not None:
        try:
            size = resolved.stat().st_size
        except OSError as exc:
            raise UnresolvableConfigError(
                f"could not stat {resolved!s}: {exc}"
            ) from exc
        if size > max_size_bytes:
            raise UnresolvableConfigError(
                f"sources.population.params.source_path is "
                f"{size:_} bytes; max permitted is {max_size_bytes:_}."
            )

    return str(resolved)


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
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
) -> ResolvedApplyArgs:
    """Map a project config to orchestrator arguments.

    Side effects (idempotent — relies on each repository's
    register_or_get / upsert semantics):

    - Upserts ``feature_type`` rows for ``region`` and ``grid_cell``.
    - Registers ``data_source`` rows for the loader chain.

    Path-sandbox parameters (Codex M6 review #11): when
    ``uploads_dir`` is provided, every client-supplied file path
    in the project config (currently ``sources.population.params.
    source_path``) is validated to resolve under that directory.
    Symlink escapes, parent traversal (``..``), and files larger
    than ``uploads_max_size_bytes`` are rejected with
    ``UnresolvableConfigError``. When ``uploads_dir`` is ``None``
    (dev / tests) no restriction applies. Production deployments
    set both via ``DeploymentConfig.storage.uploads_dir`` /
    ``uploads_max_size_bytes``.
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

    if uploads_dir is not None:
        # Validate AND canonicalize. Replace the request-supplied
        # source_path with the resolved, symlink-free path so the
        # later loader read can't be redirected by a TOCTOU swap.
        pop_params["source_path"] = _validate_sandboxed_source_path(
            pop_params["source_path"],
            uploads_dir=uploads_dir,
            max_size_bytes=uploads_max_size_bytes,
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
