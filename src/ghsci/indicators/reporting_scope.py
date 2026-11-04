"""The features a public result surface reports on.

Indicators may compute with buffered acquisition data to avoid boundary
effects, but every public result surface is scoped to the unbuffered analysis
region: the values API and the values baked into map tiles. They read this one
function, so the legend and the colours under it cannot disagree about which
cells have a value.
"""

from __future__ import annotations

from ghsci.loaders.builtins.region import analysis_region
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.backend import ProjectBackend


def reporting_scope_feature_ids(
    project_backend: ProjectBackend, grain: str
) -> set[FeatureId] | None:
    """Feature ids publishable for an indicator result grain.

    ``None`` when the project predates the explicit region feature, so
    historical tests and fixtures keep their full-result behaviour.
    """
    region = analysis_region(
        project_backend.feature.list_current_features(feature_type_slug="region")
    )
    if region is None:
        return None
    if grain == "region":
        return {region.id}
    if grain == "custom_area":
        # Clipped to the region by their loader, and nothing below applies: an area
        # has no containment edge (ADR 0020).
        return None

    # Ids only, filtered by grain in SQL. Reading a row per node plus a second
    # full read of every feature of the grain (which carries geometry and
    # attributes) purely to intersect ids costs ~605 MB and ~7 s on a real city
    # project, against ~17 MB and ~375 ms here, and it runs under the DuckDB
    # gate where that cost is multiplied by every concurrent reader.
    return project_backend.feature_relationship.list_descendant_ids_of(
        region.id,
        relationship_kind="spatial_containment",
        descendant_type_slug=grain,
    )
