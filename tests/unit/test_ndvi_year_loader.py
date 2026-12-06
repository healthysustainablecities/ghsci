"""NdviYearLoader on two synthetic Sentinel-2 scenes served by a fake STAC API."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import rasterio
import shapely.wkb
from pydantic import ValidationError

from ghsci.cache.maintenance import prune_stale_project_artifacts
from ghsci.loaders._artifact_cache import required_artifacts_available
from ghsci.loaders.builtins import ndvi_year
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

LEGACY = {"method": "legacy_ee", "metric_crs": s2.CRS}


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return s2.green_setup(tmp_path, monkeypatch)


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    s2.legacy_bucket(monkeypatch)


def _derive(
    setup: dict[str, Any], ctx: LoaderContext | Path, **params: Any
) -> CuratedWriteBatch:
    if isinstance(ctx, Path):
        ctx = s2.ndvi_year_context(ctx, **params)
    return NdviYearLoader().derive(ctx, {"region": setup["upstreams"]["region"]})


def _attrs(batch: CuratedWriteBatch) -> dict[str, Any]:
    (feature,) = batch.features
    return feature.attributes_json


def _pixels(batch: CuratedWriteBatch) -> np.ndarray:
    with rasterio.open(_attrs(batch)["path"]) as src:
        return np.asarray(src.read())


def _halves(ndvi: np.ndarray, count: np.ndarray) -> dict[int, float]:
    """Mean NDVI of the pixels seen once and of those seen twice."""
    return {
        int(n): round(float(ndvi[count == n].mean()), 3)
        for n in np.unique(count[count > 0])
    }


def test_the_sentinel_points_to_the_composite(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    batch = _derive(setup, tmp_path)
    (f,) = batch.features
    a = f.attributes_json
    assert f.type_slug == "ndvi_year" and f.source_record_ref == "ndvi_year"
    assert Path(a["path"]).name == "ndvi.tif" and Path(a["path"]).exists()
    assert a["bands"] == ["ndvi", "ndvi_count"]
    assert a["period"] == ["2025-01-01", "2026-01-01"]
    assert a["method"] == "reviewed" and a["scene_ids"] == ["S2A_a", "S2B_b"]
    assert a["scenes_found"] == 2 and a["scenes_with_clear_pixels"] == 2
    assert a["scenes_without_cloud_mask"] == []
    assert a["grid"]["res"] == 40.0 and a["grid"]["crs"] == s2.CRS
    assert a["size_bytes"] == Path(a["path"]).stat().st_size
    assert (
        len(a["layer_key"]) == 64 and Path(a["path"]).parent.name == a["layer_key"][:16]
    )
    assert shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).equals(
        s2.utm_box(0, 400)
    )
    assert {m.member_name for r in batch.required_artifacts for m in r.members} == {
        "ndvi.tif",
        "meta.json",
    }
    d = batch.details_json
    assert d["outcome"] == "ok" and d["recipe_version"] == "3"
    assert d["composite_cache"] == "built" and d["scenes_found"] == 2
    body = setup["bodies"][0]
    assert body["collections"] == ["sentinel-2-c1-l2a"]
    assert body["datetime"] == "2025-01-01T00:00:00Z/2026-01-01T00:00:00Z"
    assert body["query"] == {"eo:cloud_cover": {"lt": 90.0}}


def test_the_composite_holds_the_mean_of_clear_observations(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    ndvi, count = _pixels(_derive(setup, tmp_path))
    # the west half was seen once (2/3), the east twice (0 and 1/3)
    assert _halves(ndvi, count) == {1: 0.667, 2: 0.167}


def test_a_found_composite_gives_the_same_sentinel(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    ctx = s2.ndvi_year_context(tmp_path)
    first, again = _derive(setup, ctx), _derive(setup, ctx)
    assert again.details_json["composite_cache"] == "hit"
    assert again.features[0] == first.features[0]


def test_the_composite_is_reused_until_the_scene_list_changes(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    first = _derive(setup, tmp_path)
    again = _derive(setup, tmp_path)
    assert again.details_json["composite_cache"] == "hit"
    assert np.array_equal(_pixels(again), _pixels(first), equal_nan=True)
    setup["items"].pop()  # one scene withdrawn from the catalogue
    changed = _derive(setup, tmp_path)
    assert changed.details_json["composite_cache"] == "built"
    assert _attrs(changed)["scene_ids"] == ["S2B_b"]
    assert _attrs(changed)["layer_key"] != _attrs(first)["layer_key"]


def _blank_the_bands(items: list[dict[str, Any]]) -> None:
    for item in items:
        for asset in ("red", "nir", "scl"):
            s2.blank(item["assets"][asset]["href"])


def test_another_project_reads_the_images_the_first_downloaded(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    first = _derive(setup, s2.ndvi_year_context(tmp_path / "a", cache_dir=shared))
    _blank_the_bands(setup["items"])
    second = _derive(setup, s2.ndvi_year_context(tmp_path / "b", cache_dir=shared))
    assert second.details_json["composite_cache"] == "built"
    assert np.array_equal(_pixels(second), _pixels(first), equal_nan=True)


def test_a_repaired_composite_reads_the_images_already_kept(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """Green space off for a run, or a year and back, prunes the composite; the run
    that wants it again repairs it with ``force_refresh``. That rebuilds an output, it
    asks for no fresher bytes."""
    shared = tmp_path / "cache"
    first = _pixels(_derive(setup, s2.ndvi_year_context(tmp_path, cache_dir=shared)))
    _blank_the_bands(setup["items"])
    repair = s2.ndvi_year_context(tmp_path, cache_dir=shared).model_copy(
        update={"force_refresh": True}
    )
    rebuilt = _derive(setup, repair)
    assert rebuilt.details_json["composite_cache"] == "forced"
    assert np.array_equal(_pixels(rebuilt), first, equal_nan=True)


def test_a_forced_redownload_goes_back_to_the_files(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    _derive(setup, s2.ndvi_year_context(tmp_path, cache_dir=shared))
    _blank_the_bands(setup["items"])
    fresh = s2.ndvi_year_context(tmp_path, cache_dir=shared).model_copy(
        update={"force_refresh": True, "source_update_mode": "force_redownload"}
    )
    batch = _derive(setup, fresh)
    assert batch.details_json["outcome"] == "ok"
    assert _attrs(batch)["scenes_with_clear_pixels"] == 0


def test_a_store_that_cannot_open_costs_the_run_nothing(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    shared.mkdir()
    (shared / "imagery").write_text("a file where the store's directory goes")
    batch = _derive(setup, s2.ndvi_year_context(tmp_path, cache_dir=shared))
    assert batch.details_json["outcome"] == "ok"


def test_caching_off_keeps_no_images(tmp_path: Path, setup: dict[str, Any]) -> None:
    ctx = s2.ndvi_year_context(tmp_path).model_copy(update={"cache_enabled": False})
    assert Path(_attrs(_derive(setup, ctx))["path"]).exists()
    assert not list(tmp_path.rglob("blocks.sqlite"))


def test_a_reused_run_keeps_the_composite(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """A reused run never opens the composite. Its manifest's proof is the access
    that keeps it from the pruning at the run's end, which would otherwise delete it,
    and the next change of open spaces would download a year of images again."""
    catalog = tmp_path / "global.sqlite"
    ctx = s2.ndvi_year_context(tmp_path, cache_catalog_path=catalog)
    batch = _derive(setup, ctx)
    run_started = datetime.now(UTC)
    assert required_artifacts_available(batch.required_artifacts, catalog)
    plane = SqliteControlPlane(catalog)
    try:
        prune_stale_project_artifacts(
            ctx.artifact_dir, plane.cache_catalog, accessed_before=run_started
        )
    finally:
        plane.close()
    assert (batch.required_artifacts[0].root_path / "ndvi.tif").is_file()
    assert (batch.required_artifacts[0].root_path / "meta.json").is_file()


def test_no_scene_still_gives_one_sentinel(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    setup["items"].clear()
    batch = _derive(setup, tmp_path)
    a = _attrs(batch)
    assert a["path"] is None and a["grid"] is None and a["layer_key"] is None
    assert a["reason"] == "no_scenes" and a["scenes_found"] == 0
    assert a["scene_ids"] == [] and a["method"] == "reviewed"
    assert a["period"] == ["2025-01-01", "2026-01-01"]
    assert not batch.required_artifacts
    assert batch.details_json["outcome"] == "no_scenes"


def test_legacy_names_the_cloud_masks_it_lacked(
    tmp_path: Path, setup: dict[str, Any], bucket: None
) -> None:
    a = _attrs(_derive(setup, tmp_path, **LEGACY))
    assert a["method"] == "legacy_ee" and a["scenes_without_cloud_mask"] == []
    assert a["grid"]["res"] == 50.0


def test_scenes_without_a_cloud_mask_are_named_built_or_found(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fact only a build knows: it is kept beside the file, so the run that finds
    the composite names the same scenes as the run that built it."""
    monkeypatch.setattr(httpx, "get", s2.fake_bucket({}))
    context = s2.ndvi_year_context(tmp_path, **LEGACY)
    built, found = _derive(setup, context), _derive(setup, context)
    assert built.details_json["composite_cache"] == "built"
    assert found.details_json["composite_cache"] == "hit"
    for batch in (built, found):
        assert _attrs(batch)["scenes_without_cloud_mask"] == ["S2A_a", "S2B_b"]
        assert _attrs(batch)["scenes_with_clear_pixels"] == 0


@pytest.mark.parametrize("res", [10.0, 20.0])
def test_a_finer_pixel_still_builds(
    tmp_path: Path, setup: dict[str, Any], res: float
) -> None:
    batch = _derive(setup, tmp_path, resolution_m=res)
    assert _attrs(batch)["grid"]["res"] == res
    assert _halves(*_pixels(batch)) == {1: 0.667, 2: 0.167}


@pytest.mark.parametrize("res", [30.0, 80.0])
def test_a_pixel_size_the_scenes_do_not_hold_exactly_is_refused(
    tmp_path: Path, setup: dict[str, Any], res: float
) -> None:
    with pytest.raises(ValidationError, match="resolution_m"):
        _derive(setup, tmp_path, resolution_m=res)


def test_legacy_ee_composites_keep_their_key(
    tmp_path: Path,
    setup: dict[str, Any],
    bucket: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def key(params: dict[str, Any], where: str) -> tuple[str, str]:
        batch = _derive(setup, tmp_path / where, **params)
        return _attrs(batch)["layer_key"], batch.details_json["recipe_version"]

    legacy, reviewed = key(LEGACY, "a"), key({}, "b")
    assert legacy[1] == "2" and reviewed[1] == "3"
    monkeypatch.setattr(ndvi_year, "REVIEWED_RECIPE_VERSION", "4")
    assert key(LEGACY, "c") == legacy
    assert key({}, "d")[0] != reviewed[0]
