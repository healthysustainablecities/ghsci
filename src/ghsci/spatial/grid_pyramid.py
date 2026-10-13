"""The grid block pyramid: overview blocks built once per grid, read per tile.

Below ``PYRAMID_NATIVE_Z`` a grid tile is drawn as aggregate blocks. The PMTiles
bake builds them into its archive; the dynamic tile route used to build them on
every request, which on Rome's 172k cells cost 5–14 s for one whole-city tile.
The blocks depend only on the grid, its population and the analysis region, so
they are stored once per change of those and every overview tile reads them.

The key is a digest of exactly those inputs, through the same input-generation
identities the indicators' reuse key reads: any write to the grid, its
population, the region or the region's containment edges changes it, and a
rebuild replaces the project's pyramid whole.
"""

from __future__ import annotations

import logging
import time

from ghsci._hashing import tagged_digest
from ghsci.spatial.pmtiles import PYRAMID_DIVISOR, PYRAMID_NATIVE_Z
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.feature import GridPyramidBuild

_log = logging.getLogger(__name__)

#: Bump when the pyramid's contents change for unchanged inputs: the block
#: rule, the stored columns, or what a stored value means.
GRID_PYRAMID_PLAN_VERSION = 1


def grid_pyramid_key(project_backend: ProjectBackend) -> str:
    """Identity of everything the pyramid is built from: the current grid
    cells, their population, the region features and the containment edges
    that put cells inside the reporting scope."""
    feature = project_backend.feature
    return tagged_digest(
        "grid_pyramid",
        GRID_PYRAMID_PLAN_VERSION,
        PYRAMID_DIVISOR,
        PYRAMID_NATIVE_Z,
        feature.digest_current_features(feature_type_slug="grid_cell"),
        feature.digest_current_features(feature_type_slug="region"),
        project_backend.observation.digest_current_observations(
            attribute_key="population_total", feature_type_slug="grid_cell"
        ),
        project_backend.feature_relationship.digest_current_relationship_lineage(
            relationship_kind="spatial_containment", child_type_slug="grid_cell"
        ),
    )


def current_grid_pyramid(project_backend: ProjectBackend) -> str | None:
    """The key of the stored pyramid that matches the current grid, or ``None``
    when none is stored yet (overview tiles then build their blocks per read)."""
    key = grid_pyramid_key(project_backend)
    return key if project_backend.feature.grid_pyramid_exists(pyramid_key=key) else None


def ensure_grid_pyramid(project_backend: ProjectBackend) -> GridPyramidBuild | None:
    """Store the pyramid for the current grid unless it already is.

    Values stop at the reporting scope the bake and ``/values`` use — read from
    the one function all three share, so the three cannot disagree about which
    cells carry a value. ``None`` when nothing needed building."""
    # Deferred: ghsci.indicators imports the storage adapters, which import
    # ghsci.spatial.
    from ghsci.indicators.reporting_scope import reporting_scope_feature_ids

    started = time.perf_counter()
    key = grid_pyramid_key(project_backend)
    if project_backend.feature.grid_pyramid_exists(pyramid_key=key):
        return None
    scope = reporting_scope_feature_ids(project_backend, "grid_cell")
    built = project_backend.feature.build_grid_pyramid(pyramid_key=key, scope=scope)
    if built is not None:
        _log.info(
            "grid block pyramid built",
            extra={
                "event": "grid_pyramid_built",
                "component": "orchestrator",
                "cells": built.cells,
                "blocks": built.blocks,
                "duration_seconds": round(time.perf_counter() - started, 3),
            },
        )
    return built
