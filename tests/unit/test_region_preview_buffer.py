"""Tier 2 — region preview returns the real boundary AND the buffer halo.

The AOI map depiction needs both: ``geometry_geojson`` is always the real
analysis boundary; ``buffer_geojson`` is the ``region.buffer_m`` acquisition
halo (or ``None`` when no buffer). A bounds region is deterministic — no network.
"""

from __future__ import annotations

import pytest
import shapely.geometry

from ghsci.api.region_service import RegionPreviewRequest, preview_region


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
def test_preview_has_no_buffer_when_buffer_zero() -> None:
    summary = preview_region(_request(0.0), geocoder=None, deployment=None)
    assert summary.geometry_geojson is not None
    assert summary.buffer_geojson is None
