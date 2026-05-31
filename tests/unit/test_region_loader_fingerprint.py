"""Tier 2 — ``RegionLoader.source_fingerprint`` content-identity contract.

``kind="file"`` and ``urban_clip`` read external polygon files; the fingerprint
must track their bytes so a re-apply after the file changes at the same path
cannot reuse a stale ingestion_run (runner contract). ``kind="bounds"`` with no
``urban_clip`` reads no files — its fingerprint is a stable hash of the
region-defining params and must never raise or return ``None``.

The fingerprint only hashes bytes (it does not parse geometry), so these tests
use plain files rather than valid GeoJSON.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.loaders.builtins.region import RegionLoader


def _file_params(polygon_path: Path, *, urban_clip: Path | None = None) -> dict:
    params: dict = {
        "kind": "file",
        "region_file": {"polygon_path": str(polygon_path)},
        "feature_type_id": "00000000-0000-0000-0000-000000000001",
    }
    if urban_clip is not None:
        params["urban_clip"] = {"polygon_path": str(urban_clip)}
    return params


@pytest.mark.unit
def test_file_fingerprint_changes_when_polygon_bytes_change(tmp_path: Path) -> None:
    poly = tmp_path / "region.geojson"
    poly.write_bytes(b"v1 polygon bytes")
    fp1 = RegionLoader.source_fingerprint(_file_params(poly))
    poly.write_bytes(b"v2 polygon bytes - same path, different content")
    fp2 = RegionLoader.source_fingerprint(_file_params(poly))
    assert fp1 != fp2
    # Same path + same bytes → identical fingerprint (deterministic replay).
    assert fp2 == RegionLoader.source_fingerprint(_file_params(poly))


@pytest.mark.unit
def test_fingerprint_tracks_urban_clip_bytes(tmp_path: Path) -> None:
    poly = tmp_path / "region.geojson"
    poly.write_bytes(b"region bytes")
    urban = tmp_path / "urban.geojson"
    urban.write_bytes(b"urban v1")
    fp1 = RegionLoader.source_fingerprint(_file_params(poly, urban_clip=urban))
    urban.write_bytes(b"urban v2 - rural periphery trimmed differently")
    fp2 = RegionLoader.source_fingerprint(_file_params(poly, urban_clip=urban))
    assert fp1 != fp2
    # Adding an urban_clip changes the fingerprint vs region-only.
    assert RegionLoader.source_fingerprint(_file_params(poly)) != fp1


@pytest.mark.unit
def test_missing_region_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        RegionLoader.source_fingerprint(_file_params(tmp_path / "absent.geojson"))


@pytest.mark.unit
def test_bounds_fingerprint_is_stable_and_bbox_sensitive() -> None:
    base = {
        "kind": "bounds",
        "bbox": (-15.5, 28.0, -15.3, 28.2),
        "crs": "EPSG:4326",
        "feature_type_id": "00000000-0000-0000-0000-000000000001",
    }
    fp1 = RegionLoader.source_fingerprint(base)
    # Stable across calls (no file read, never raises).
    assert fp1 == RegionLoader.source_fingerprint(base)
    # A different bbox yields a different fingerprint.
    shifted = {**base, "bbox": (-15.6, 28.0, -15.3, 28.2)}
    assert RegionLoader.source_fingerprint(shifted) != fp1


@pytest.mark.unit
def test_bounds_with_urban_clip_hashes_the_file(tmp_path: Path) -> None:
    """``urban_clip`` reads a file even under ``kind="bounds"`` — the
    fingerprint must hash it, not fall back to the params-only hash."""
    urban = tmp_path / "urban.geojson"
    urban.write_bytes(b"urban centre polygon")
    params = {
        "kind": "bounds",
        "bbox": (-15.5, 28.0, -15.3, 28.2),
        "crs": "EPSG:4326",
        "urban_clip": {"polygon_path": str(urban)},
        "feature_type_id": "00000000-0000-0000-0000-000000000001",
    }
    fp1 = RegionLoader.source_fingerprint(params)
    urban.write_bytes(b"urban centre polygon - revised")
    assert RegionLoader.source_fingerprint(params) != fp1


@pytest.mark.unit
def test_fingerprint_rejects_symlink(tmp_path: Path) -> None:
    """Parity with the GtfsLoader guard: a symlinked polygon path is
    rejected so the fingerprint can't be silently retargeted by swapping
    the link's destination."""
    real = tmp_path / "real.geojson"
    real.write_bytes(b"polygon bytes")
    link = tmp_path / "link.geojson"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        RegionLoader.source_fingerprint(_file_params(link))
