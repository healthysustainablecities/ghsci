"""Tier 2 — shared upload staging and preview cache."""

from __future__ import annotations

import tempfile
from pathlib import Path

import geopandas as gpd
import pytest
from pydantic import BaseModel
from shapely.geometry import box

from ghsci.api.errors import RegionResolutionError
from ghsci.api.upload_staging import cached_preview, staged_vector_upload
from ghsci.caching import get_cache
from ghsci.settings.deployment import DeploymentConfig
from ghsci.settings.examples import las_palmas_template


def _deployment(tmp_path: Path) -> DeploymentConfig:
    uploads = tmp_path / "uploads"
    uploads.mkdir(exist_ok=True)
    return DeploymentConfig.model_validate(
        {
            "storage": {"uploads_dir": str(uploads)},
            "cache": {"dir": str(tmp_path / "cache")},
        }
    )


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame(
        {"name": ["x"]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(path, driver="GeoJSON")
    return path


@pytest.mark.unit
def test_staged_upload_rejects_another_users_file(tmp_path: Path) -> None:
    deployment = _deployment(tmp_path)
    theirs = _write(tmp_path / "uploads" / "bob" / "areas.geojson")

    with pytest.raises(
        RegionResolutionError, match="x.path resolves outside the configured uploads"
    ):
        with staged_vector_upload(
            str(theirs), deployment=deployment, owner_id="alice", field_label="x.path"
        ):
            pytest.fail("must not yield another user's file")


@pytest.mark.unit
def test_staged_upload_allows_bundled_example(tmp_path: Path) -> None:
    deployment = _deployment(tmp_path)
    example = las_palmas_template().region.path

    with staged_vector_upload(
        example, deployment=deployment, owner_id="alice", field_label="x.path"
    ) as (local, digest):
        assert Path(local).is_file()
        assert len(digest) == 64


@pytest.mark.unit
def test_staged_upload_removes_staging_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = _deployment(tmp_path)
    example = las_palmas_template().region.path
    made: list[Path] = []
    real = tempfile.mkdtemp

    def _spy(*args: object, **kwargs: object) -> str:
        d = real(*args, **kwargs)  # type: ignore[arg-type]
        made.append(Path(d))
        return d

    monkeypatch.setattr(tempfile, "mkdtemp", _spy)

    with pytest.raises(RuntimeError, match="boom"):
        with staged_vector_upload(
            example, deployment=deployment, owner_id=None, field_label="x.path"
        ):
            raise RuntimeError("boom")

    assert len(made) == 1
    assert not made[0].exists()


@pytest.mark.unit
def test_staged_upload_without_uploads_dir_reads_in_place(tmp_path: Path) -> None:
    f = _write(tmp_path / "a.geojson")
    with staged_vector_upload(
        str(f), deployment=None, owner_id=None, field_label="x.path"
    ) as (local, _):
        assert local == str(f)
    with pytest.raises(RegionResolutionError, match="does not exist"):
        with staged_vector_upload(
            str(tmp_path / "nope.geojson"),
            deployment=None,
            owner_id=None,
            field_label="x.path",
        ):
            pass


class _M(BaseModel):
    value: int


@pytest.mark.unit
def test_cached_preview_recomputes_a_stale_entry(tmp_path: Path) -> None:
    deployment = _deployment(tmp_path)
    get_cache("region_preview", deployment).set("k", {"bad": 1})
    calls: list[int] = []

    def compute() -> _M:
        calls.append(1)
        return _M(value=7)

    assert (
        cached_preview("region_preview", "k", _M, compute, deployment=deployment).value
        == 7
    )
    assert len(calls) == 1
    assert get_cache("region_preview", deployment).get("k") == {"value": 7}
    assert (
        cached_preview("region_preview", "k", _M, compute, deployment=deployment).value
        == 7
    )
    assert len(calls) == 1


@pytest.mark.unit
def test_staged_upload_without_uploads_dir_applies_no_file_rule(
    tmp_path: Path,
) -> None:
    """The region's run checks the file kind only when ``uploads_dir`` is set."""
    shapefile = tmp_path / "areas.shp"
    shapefile.write_bytes(b"")

    with staged_vector_upload(
        str(shapefile), deployment=None, owner_id=None, field_label="x.path"
    ) as (local, _):
        assert local == str(shapefile)


@pytest.mark.unit
def test_staged_upload_with_uploads_dir_refuses_a_multi_file_dataset(
    tmp_path: Path,
) -> None:
    deployment = _deployment(tmp_path)
    shapefile = tmp_path / "uploads" / "areas.shp"
    shapefile.write_bytes(b"")

    with pytest.raises(RegionResolutionError, match="single-file vector formats"):
        with staged_vector_upload(
            str(shapefile), deployment=deployment, owner_id=None, field_label="x.path"
        ):
            pytest.fail("must not yield a multi-file dataset")


@pytest.mark.unit
@pytest.mark.parametrize("uploads", [False, True], ids=["in_place", "staged"])
def test_staged_upload_always_refuses_a_multi_file_dataset(
    tmp_path: Path, uploads: bool
) -> None:
    """``single_file="always"`` checks the file kind in both branches, as the
    custom-areas run does."""
    deployment = _deployment(tmp_path) if uploads else None
    shapefile = tmp_path / "uploads" / "areas.shp"
    shapefile.parent.mkdir(exist_ok=True)
    shapefile.write_bytes(b"")

    with pytest.raises(RegionResolutionError, match="single-file vector formats"):
        with staged_vector_upload(
            str(shapefile),
            deployment=deployment,
            owner_id=None,
            field_label="x.path",
            single_file="always",
        ):
            pytest.fail("must not yield a multi-file dataset")
