"""Tier 2 — region-preview result cache.

A second identical preview must be served from the on-disk cache without
re-resolving the ROI (and, transitively, without re-geocoding). A bounds
region is deterministic and needs no network.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import ghsci.api.region_service as region_service
from ghsci.api.region_service import RegionPreviewRequest, preview_region
from ghsci.settings.deployment import DeploymentConfig
from ghsci.testing import FakeGeocodingService


def _request() -> RegionPreviewRequest:
    return RegionPreviewRequest.model_validate(
        {
            "region": {"kind": "bounds", "bbox": [-15.5, 28.0, -15.3, 28.2]},
            "include_geometry": True,
        }
    )


@pytest.mark.unit
def test_identical_preview_is_served_from_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = DeploymentConfig(cache={"dir": str(tmp_path / "cache")})

    calls: list[int] = []
    real_resolve = region_service.resolve_roi

    def _spy(*args: object, **kwargs: object) -> object:
        calls.append(1)
        return real_resolve(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(region_service, "resolve_roi", _spy)

    first = preview_region(_request(), geocoder=None, deployment=deployment)
    second = preview_region(_request(), geocoder=None, deployment=deployment)

    assert len(calls) == 1  # second served from cache — no recompute
    assert second.preview_hash == first.preview_hash
    assert second.area_sqkm == first.area_sqkm
    assert (tmp_path / "cache" / "region_preview").is_dir()


@pytest.mark.unit
def test_no_deployment_does_not_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real_resolve = region_service.resolve_roi

    def _spy(*args: object, **kwargs: object) -> object:
        calls.append(1)
        return real_resolve(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(region_service, "resolve_roi", _spy)

    preview_region(_request(), geocoder=None, deployment=None)
    preview_region(_request(), geocoder=None, deployment=None)
    assert len(calls) == 2  # NullCache → every call recomputes


@pytest.mark.unit
def test_preview_derives_country_code_when_requested() -> None:
    request = RegionPreviewRequest.model_validate(
        {
            "region": {"kind": "bounds", "bbox": [7.57, 45.0, 7.78, 45.15]},
            "derive_country_code": True,
        }
    )
    geocoder = FakeGeocodingService(reverse_country_code="IT")

    result = preview_region(request, geocoder=geocoder, deployment=None)

    assert result.provenance["country_code"] == "IT"
    assert len(geocoder.calls) == 1
    assert geocoder.calls[0]["reverse_lon"] == pytest.approx(7.675)
    assert geocoder.calls[0]["reverse_lat"] == pytest.approx(45.075)
