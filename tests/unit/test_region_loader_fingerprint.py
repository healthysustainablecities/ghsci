"""Tier 2 — ``RegionLoader.source_fingerprint`` content-identity contract.

``kind="file"`` reads an external polygon file; the fingerprint must track its
bytes so a re-apply after the file changes at the same path cannot reuse a
stale ingestion_run (runner contract). ``kind="bounds"`` reads no files — its
fingerprint is a stable hash of the region-defining params and must never raise
or return ``None``.

The fingerprint only hashes bytes (it does not parse geometry), so these tests
use plain files rather than valid GeoJSON.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.loaders.builtins.region import RegionLoader


def _file_params(path: Path) -> dict:
    return {
        "kind": "file",
        "file": {"path": str(path)},
        "feature_type_id": "00000000-0000-0000-0000-000000000001",
    }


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
def test_file_fingerprint_and_reuse_key_ignore_the_staged_path(tmp_path: Path) -> None:
    """The resolver stages every upload to a fresh random path. Identical bytes
    at another path must be the same input, or a file region re-keys every
    loader on every apply."""
    from uuid import uuid4

    from ghsci.loaders._ingestion import ingestion_idempotency_key

    first = tmp_path / "staged_a.geojson"
    second = tmp_path / "staged_b.geojson"
    first.write_bytes(b"same polygon bytes")
    second.write_bytes(b"same polygon bytes")
    assert RegionLoader.source_fingerprint(
        _file_params(first)
    ) == RegionLoader.source_fingerprint(_file_params(second))

    project, source = uuid4(), uuid4()

    def key(params: dict) -> str:
        return ingestion_idempotency_key(
            project_id=project,
            source_id=source,
            code_version="v1",
            spec=RegionLoader.__loader_spec__,
            params=params,
            upstream_ingestion_run_ids=[],
            source_content_sha256=RegionLoader.source_fingerprint(params),
        )

    assert key(_file_params(first)) == key(_file_params(second))
    # The rest of the file spec still counts.
    layered = {**_file_params(second), "file": {"path": str(second), "layer": "x"}}
    assert key(layered) != key(_file_params(second))


@pytest.mark.unit
def test_file_fingerprint_changes_when_source_crs_changes(tmp_path: Path) -> None:
    poly = tmp_path / "region.geojson"
    poly.write_bytes(b"same polygon bytes")
    fp1 = RegionLoader.source_fingerprint(
        {
            **_file_params(poly),
            "file": {"path": str(poly), "source_crs": "EPSG:4326"},
        }
    )
    fp2 = RegionLoader.source_fingerprint(
        {
            **_file_params(poly),
            "file": {"path": str(poly), "source_crs": "EPSG:3857"},
        }
    )
    assert fp1 != fp2


@pytest.mark.unit
def test_missing_region_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        RegionLoader.source_fingerprint(_file_params(tmp_path / "absent.geojson"))


@pytest.mark.unit
def test_bounds_fingerprint_is_stable_and_bbox_sensitive() -> None:
    base = {
        "kind": "bounds",
        "bounds": {"bbox": [-15.5, 28.0, -15.3, 28.2], "crs": "EPSG:4326"},
        "feature_type_id": "00000000-0000-0000-0000-000000000001",
    }
    fp1 = RegionLoader.source_fingerprint(base)
    # Stable across calls (no file read, never raises).
    assert fp1 == RegionLoader.source_fingerprint(base)
    # A different bbox yields a different fingerprint.
    shifted = {
        **base,
        "bounds": {"bbox": [-15.6, 28.0, -15.3, 28.2], "crs": "EPSG:4326"},
    }
    assert RegionLoader.source_fingerprint(shifted) != fp1


@pytest.mark.unit
def test_wkt_and_geojson_fingerprints_are_geometry_sensitive() -> None:
    wkt = {
        "kind": "wkt",
        "wkt": {
            "wkt": "POLYGON((0 0,1 0,1 1,0 1,0 0))",
            "crs": "EPSG:4326",
        },
        "feature_type_id": "00000000-0000-0000-0000-000000000001",
    }
    geojson = {
        "kind": "geojson",
        "geojson": {
            "geojson": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
            }
        },
        "feature_type_id": "00000000-0000-0000-0000-000000000001",
    }
    shifted_wkt = {
        **wkt,
        "wkt": {
            "wkt": "POLYGON((0 0,2 0,2 2,0 2,0 0))",
            "crs": "EPSG:4326",
        },
    }
    assert RegionLoader.source_fingerprint(wkt) == RegionLoader.source_fingerprint(wkt)
    assert RegionLoader.source_fingerprint(geojson) == RegionLoader.source_fingerprint(
        geojson
    )
    assert RegionLoader.source_fingerprint(
        shifted_wkt
    ) != RegionLoader.source_fingerprint(wkt)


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
