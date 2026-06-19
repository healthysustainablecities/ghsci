"""Project-DB provisioning for an apply — the side-effecting half of the
resolver.

``provision_apply`` performs every idempotent project-DB write the apply needs
(feature-type upserts, source-catalog registrations, the Layer-A walkability
benchmark bootstrap) and returns the resulting ids as a ``Provisioned`` value.
The param-shaping half (``apply_resolution``) then consumes those ids without
touching the backend, so resolution is a pure function and unit-testable.

OSM is a mandatory source (``ProjectSources.osm`` is required), so the OSM
feature types + sources are always provisioned; only the GTFS source is
conditional (on ``sources.gtfs``).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.catalog.resolution import resolve_source_selection
from ghsci.settings.metadata import DatasetMetadata
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.ids import DataSourceId, FeatureTypeId
from ghsci.storage.interfaces.backend import ProjectBackend

# Citation fallback for derived chain links that have no external upstream
# attribution (region, network, sample_points, poi, open_space — all produced
# from the project's own inputs). Distinct from OSM/GTFS citations, which carry
# the upstream dataset's real attribution.
_CITATION_FALLBACK = {
    "title": "auto-registered",
    "attribution": "auto-registered",
    "license": "CC0-1.0",
    "citations": ["auto-registered"],
}


def _citation(
    meta: DatasetMetadata | None,
    *,
    fallback: dict[str, Any] = _CITATION_FALLBACK,
) -> dict[str, Any]:
    """Source-catalog ``citation`` dict from dataset metadata.

    The single assembly point for the ``{"title", "attribution",
    "license", "citations"}`` shape ``register_or_get_source`` expects —
    OSM, GTFS, and population all route through here so the keys can
    never drift between call sites. ``meta`` should be the RESOLVED
    metadata (``resolve_source_selection(...).metadata``) so preset-backed
    sources carry the preset's provenance, not a hardcoded fallback.
    """
    if meta is None:
        return dict(fallback)
    return {
        "title": meta.title,
        "attribution": meta.attribution,
        "license": meta.license,
        "citations": list(meta.citations),
    }


class Provisioned(BaseModel):
    """The project-DB ids ``provision_apply`` created, consumed by resolution.

    ``feature_type_ids`` is keyed by ``type_slug`` (region, grid_cell, network,
    sample_point, poi, open_space, pt_stop); ``sources`` is keyed by the
    loader **integration role** (matching ``params_by_role`` keys) — note the
    population raster source lives under ``"raster_grid"`` (its role), even
    though the catalog slot is ``"population"``.
    """

    model_config = ConfigDict(extra="forbid")

    feature_type_ids: dict[str, FeatureTypeId]
    sources: dict[str, DataSourceId]


def provision_apply(
    project_config: ProjectConfig,
    project_backend: ProjectBackend,
) -> Provisioned:
    """Idempotently provision the apply's feature types + sources.

    Relies on each repository's ``register_or_get`` / ``upsert`` semantics —
    safe to re-run. Returns the created ids for ``apply_resolution`` to shape
    into ``params_by_role`` without any further backend access.
    """
    backend = project_backend
    ft: dict[str, FeatureTypeId] = {}
    src: dict[str, DataSourceId] = {}

    # ---- Base feature types: region + grid_cell -------------------
    ft["region"] = backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    ).id
    ft["grid_cell"] = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        # Required so the worker can perform direct containment grouping for
        # Family-5 (city roll-ups: pop_*) indicators — without it,
        # ``IndicatorResultInput(grouped_by='region')`` on a grid_cell-grain
        # upstream raises "transitive grouping is not supported".
        parent_type_slug="region",
    ).id

    # ---- Base sources: region + population (raster_grid role) ------
    src["region"] = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        # The data-source catalog CATEGORY for the project's region (AOI).
        integration_role="region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION_FALLBACK,
    ).id

    # Single raster source — RasterGridLoader emits both grid_cell features
    # (geometry = pixel polygon) and per-pixel observations. No separate grid
    # source needed: the raster IS the grid. Stored under the "raster_grid"
    # role key (matching params_by_role) though the catalog slot is "population".
    pop_sel = resolve_source_selection(project_config.sources.population)
    pop_fetch = pop_sel.params.get("fetch")
    pop_provider = "GHS-POP"
    if isinstance(pop_fetch, dict):
        pop_provider = {"worldpop": "WorldPop", "ghsl": "GHS-POP"}.get(
            str(pop_fetch.get("provider")), "GHS-POP"
        )
    # Citation from the RESOLVED metadata so a preset-backed source (e.g.
    # worldpop_r2025a, where the raw selection carries no metadata) records the
    # preset's real provenance instead of a hardcoded GHS-POP fallback.
    src["raster_grid"] = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider=pop_provider,
        storage_type="raster",
        integration_role="population",
        loader=project_config.sources.population.loader,
        upstream_version="v1",
        preset_id=None,
        citation=_citation(pop_sel.metadata),
    ).id

    # ---- OSM-chain feature types ----------------------------------
    ft["network"] = backend.feature_type.upsert_feature_type(
        type_slug="network",
        name="Pedestrian Network",
        geometry_family="polygon",
    ).id
    ft["sample_point"] = backend.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
        # Required so the worker can perform direct containment grouping for
        # Family-2-gc / Family-4 (grid roll-ups) indicators.
        parent_type_slug="grid_cell",
    ).id
    ft["poi"] = backend.feature_type.upsert_feature_type(
        type_slug="poi",
        name="Point of Interest",
        geometry_family="point",
    ).id
    ft["open_space"] = backend.feature_type.upsert_feature_type(
        type_slug="open_space",
        name="Public Open Space",
        geometry_family="polygon",
    ).id
    ft["pt_stop"] = backend.feature_type.upsert_feature_type(
        type_slug="pt_stop",
        name="Public Transit Stop",
        geometry_family="point",
    ).id

    # Layer A walkability benchmark: required input for the
    # sp_walkability_index → pop_walkability chain.
    from ghsci.indicators.builtins.walkability_benchmark import (
        bootstrap_walkability_benchmark,
    )

    bootstrap_walkability_benchmark(backend)

    # ---- OSM + Network sources ------------------------------------
    # Resolved (preset defaults + user overrides merged) so a preset-backed OSM
    # source carries its preset's params AND provenance metadata.
    resolved_osm = resolve_source_selection(project_config.sources.osm)
    src["osm"] = backend.source_catalog.register_or_get_source(
        slot_name="osm",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader=project_config.sources.osm.loader,
        upstream_version="v1",
        preset_id=None,
        citation=_citation(resolved_osm.metadata),
    ).id
    # NetworkLoader is fully derived; register the slot so its upstream_loaders
    # declaration resolves and lineage records the source. Role "custom" because
    # the catalog enum has no first-class "network" entry — separate migration.
    src["network"] = backend.source_catalog.register_or_get_source(
        slot_name="network",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="network",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION_FALLBACK,
    ).id

    # ---- Accessibility chain sources (sample_points/poi/open_space) ----
    for slot in ("sample_points", "poi", "open_space"):
        src[slot] = backend.source_catalog.register_or_get_source(
            slot_name=slot,
            provider="derived",
            storage_type="vector",
            # No first-class enum entry for these derived chain links downstream
            # of OSM; "custom" is the documented bucket until a future migration
            # extends the IntegrationRole enum.
            integration_role="custom",
            loader=slot,
            upstream_version="v1",
            preset_id=None,
            citation=_CITATION_FALLBACK,
        ).id

    # ---- GTFS source (only when configured) -----------------------
    if project_config.sources.gtfs:
        # Citation from the first entry's RESOLVED metadata (preset-backed
        # entries inherit the preset's provenance).
        gtfs_meta = resolve_source_selection(project_config.sources.gtfs[0]).metadata
        src["gtfs"] = backend.source_catalog.register_or_get_source(
            slot_name="gtfs",
            provider="derived",
            storage_type="gtfs",
            integration_role="gtfs",
            loader="gtfs",
            upstream_version="v1",
            preset_id=None,
            citation=_citation(gtfs_meta),
        ).id

    return Provisioned(feature_type_ids=ft, sources=src)


__all__ = ["Provisioned", "provision_apply"]
