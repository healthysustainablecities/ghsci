"""Each project's study area drawn small, for its card on the home page.

Drawn once per data preparation, when its output is published, from the analysis
region that preparation wrote, and stored against that output
(``region_thumbnail``). Projects prepared before thumbnails existed are filled in
the background when the API starts. A thumbnail is a convenience: failing to
draw one never fails a run or a start; the card shows a placeholder instead.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

import shapely
from shapely.geometry import mapping

from ghsci.loaders.builtins.region import analysis_region
from ghsci.roi._geometry import geodesic_area_km2
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.sqlite.repositories.region_thumbnail import RegionThumbnail
from ghsci.templates.preview import region_ring_paths

_LOG = logging.getLogger("ghsci.api.region_thumbnails")

THUMBNAIL_WIDTH = 160
THUMBNAIL_HEIGHT = 100
#: Simplification tolerance, as a share of the region's longer side: about a
#: quarter of a thumbnail unit, so the drawn shape is unchanged while a
#: metropolitan boundary's thousands of vertices fall to a few hundred.
_SIMPLIFY_SHARE = 1 / 640


def draw_region_thumbnail(project_backend: ProjectBackend) -> RegionThumbnail | None:
    """The project's analysis region as a thumbnail, or ``None`` when it has no
    region feature."""
    region = analysis_region(
        project_backend.feature.list_current_features(feature_type_slug="region")
    )
    if region is None:
        return None
    polygon = shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex))
    min_x, min_y, max_x, max_y = polygon.bounds
    outline = polygon.simplify(
        max(max_x - min_x, max_y - min_y) * _SIMPLIFY_SHARE, preserve_topology=True
    )
    paths = region_ring_paths(
        {"features": [{"geometry": mapping(outline)}]},
        width=THUMBNAIL_WIDTH,
        height=THUMBNAIL_HEIGHT,
        pad=2,
    )
    return RegionThumbnail(
        area_km2=geodesic_area_km2(polygon), outline_path="".join(paths)
    )


def record_region_thumbnail(
    plane: Any, project_backend: ProjectBackend, phase_output_id: str
) -> bool:
    """Draw and store the thumbnail of a data-preparation output. ``False`` when
    the project has no region to draw."""
    thumbnail = draw_region_thumbnail(project_backend)
    if thumbnail is None:
        return False
    plane.region_thumbnail.put(phase_output_id, thumbnail)
    return True


def fill_missing_region_thumbnails(
    plane: Any, open_project_backend: Callable[[ProjectId], ProjectBackend]
) -> int:
    """Draw the thumbnails that current data-preparation outputs lack, one
    project at a time; how many were drawn.

    A project with a run in progress is skipped: its database belongs to the
    run, and publishing the run's data preparation draws its thumbnail anyway.
    One project failing does not stop the others; the next start retries it.
    """
    running = {
        workflow.project_id for workflow in plane.workflow.list_non_terminal_workflows()
    }
    drawn = 0
    for project_id, output_id in plane.region_thumbnail.missing(""):
        if project_id in running:
            continue
        try:
            project_backend = open_project_backend(ProjectId(UUID(project_id)))
            if record_region_thumbnail(plane, project_backend, output_id):
                drawn += 1
        except Exception:  # noqa: BLE001 - one project must not stop the others
            _LOG.warning(
                "could not draw the region thumbnail of project %s",
                project_id,
                exc_info=True,
            )
    return drawn


__all__ = [
    "THUMBNAIL_HEIGHT",
    "THUMBNAIL_WIDTH",
    "draw_region_thumbnail",
    "fill_missing_region_thumbnails",
    "record_region_thumbnail",
]
