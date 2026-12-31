"""Tier 2 — region preview returns the real boundary AND the buffer halo.

The AOI map depiction needs both: ``geometry_geojson`` is always the real
analysis boundary; ``buffer_geojson`` is the ``region.buffer_m`` acquisition
halo (or ``None`` when no buffer). A bounds region is deterministic — no network.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import shapely.geometry

from ghsci.api.errors import ProjectionRefusedError, RegionResolutionError
from ghsci.api.region_service import RegionPreviewRequest, preview_region
from ghsci.loaders.builtins._grid_allocation import MAX_MATERIALIZED_GRID_CELLS
from ghsci.settings.deployment import DeploymentConfig


def _request(buffer_m: float) -> RegionPreviewRequest:
    # buffer_m is a region property now — it rides inside the region payload.
    return RegionPreviewRequest.model_validate(
        {
            "region": {
                "kind": "bounds",
                "bbox": [-15.47, 28.06, -15.33, 28.18],
                "buffer_m": buffer_m,
            },
            "include_geometry": True,
        }
    )


@pytest.mark.unit
def test_preview_returns_real_boundary_and_buffer_when_buffered() -> None:
    summary = preview_region(_request(1600.0), geocoder=None, deployment=None)

    assert summary.geometry_geojson is not None  # the REAL analysis boundary
    assert summary.buffer_geojson is not None  # the acquisition halo

    real = shapely.geometry.shape(summary.geometry_geojson)
    buffer = shapely.geometry.shape(summary.buffer_geojson)
    # The buffer strictly contains the real boundary and is larger.
    assert buffer.area > real.area
    assert buffer.contains(real.buffer(-1e-9))
    # bbox covers the buffer so a map fits the whole AOI; area stays the region.
    assert summary.bbox[0] <= real.bounds[0] and summary.bbox[2] >= real.bounds[2]


@pytest.mark.unit
def test_preview_estimates_grid_cells_and_stays_quiet_under_the_ceiling() -> None:
    # ~14×13 km at the default 100 m grain: ~20k cells, well under 250k.
    summary = preview_region(_request(0.0), geocoder=None, deployment=None)
    assert summary.geometry_geojson is not None
    assert summary.buffer_geojson is None  # nothing to buffer
    assert summary.estimated_grid_cells is not None
    assert 10_000 < summary.estimated_grid_cells < 40_000
    assert summary.grid_cell_warning is None


@pytest.mark.unit
def test_preview_warns_when_the_grain_would_bust_the_ceiling() -> None:
    """The mid-pipeline loader refusal must be announced at region-preview
    time: same estimator, same ceiling, phrased as a warning field."""
    request = _request(0.0).model_copy(update={"grid_size_m": 5.0})
    summary = preview_region(request, geocoder=None, deployment=None)
    assert summary.estimated_grid_cells is not None
    assert summary.estimated_grid_cells > MAX_MATERIALIZED_GRID_CELLS
    assert summary.grid_cell_warning is not None
    # Plain words, with the numbers (the wording itself is pinned in
    # test_region_grid_warning.py).
    assert summary.grid_cell_warning.startswith("At 5 m, this region would have about")
    assert f"The limit is {MAX_MATERIALIZED_GRID_CELLS:,}" in summary.grid_cell_warning


def _projected(
    bbox: list[float], metric_crs: dict[str, object]
) -> RegionPreviewRequest:
    return RegionPreviewRequest.model_validate(
        {"region": {"kind": "bounds", "bbox": bbox}, "buffer_crs": metric_crs}
    )


@pytest.mark.unit
def test_preview_refuses_a_projection_the_run_would_refuse() -> None:
    toronto = _projected([-79.6, 43.6, -79.2, 43.85], {"id": "EPSG:3978"})
    with pytest.raises(ProjectionRefusedError, match="true to scale"):
        preview_region(toronto, geocoder=None, deployment=None)


@pytest.mark.unit
def test_preview_refuses_a_region_at_the_180_meridian_as_a_region() -> None:
    """Not as a projection: no other one would help."""
    fiji = _projected([179.7, -17.0, 179.99, -16.7], {"id": "EPSG:3978"})
    with pytest.raises(RegionResolutionError, match="180° meridian"):
        preview_region(fiji, geocoder=None, deployment=None)


@pytest.mark.unit
def test_preview_keeps_an_accepted_distortion(tmp_path: Path) -> None:
    """The cached answer of one is never the other's."""
    deployment = DeploymentConfig(cache={"dir": str(tmp_path / "cache")})
    bbox = [-15.5, 28.0, -15.3, 28.2]
    accepted = _projected(bbox, {"id": "EPSG:5635", "accept_distortion": True})
    summary = preview_region(accepted, geocoder=None, deployment=deployment)
    assert summary.buffer_geojson is not None
    with pytest.raises(ProjectionRefusedError, match="true to scale"):
        preview_region(
            _projected(bbox, {"id": "EPSG:5635"}), geocoder=None, deployment=deployment
        )
