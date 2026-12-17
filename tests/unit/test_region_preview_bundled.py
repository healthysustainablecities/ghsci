"""Tier 2 — region preview accepts the bundled example region in uploads mode.

Codex plan-review #2: the preview path has its own staging call, separate from
apply's ``validate_static_apply_config``. Without the exact-file allowlist
there, production uploads mode would reject the example region in the Region
settings preview even though the apply succeeds.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.api.region_service import (
    RegionPreviewRequest,
    preview_region,
)
from ghsci.settings.deployment import DeploymentConfig
from ghsci.settings.examples import las_palmas_template


def _deployment(uploads_dir: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {"storage": {"uploads_dir": str(uploads_dir)}}
    )


@pytest.mark.unit
def test_preview_stages_bundled_example_region_in_uploads_mode(
    tmp_path: Path,
) -> None:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    cfg = las_palmas_template()
    request = RegionPreviewRequest.model_validate(
        {
            "region": cfg.region.model_dump(mode="json"),
            "include_geometry": True,
        }
    )

    summary = preview_region(
        request, geocoder=None, deployment=_deployment(uploads_dir)
    )

    assert summary.geometry_geojson is not None
    assert summary.buffer_geojson is not None  # buffer_m=1600 rides in region
