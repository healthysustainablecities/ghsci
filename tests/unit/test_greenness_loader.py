"""GreennessLoader on two synthetic Sentinel-2 scenes served by a fake STAC API."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import rasterio

from ghsci.cache.maintenance import prune_stale_project_artifacts
from ghsci.loaders._artifact_cache import required_artifacts_available
from ghsci.loaders.builtins.greenness import GreennessLoader
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    items = s2.scenes(tmp_path)
    bodies: list[dict] = []
    monkeypatch.setattr(httpx, "post", s2.fake_search(items, bodies))
    region = s2.feature("region", "project_region", s2.utm_box(0, 400))
    park = s2.feature("open_space", "open_space_1", s2.utm_box(50, 150))
    west_cell = s2.feature("grid_cell", "px_0_0", s2.utm_box(0, 200))
    east_cell = s2.feature("grid_cell", "px_0_1", s2.utm_box(200, 400))
    upstreams = {
        "region": s2.upstream("region", [region]),
        "open_space": s2.upstream("open_space", [park]),
        "raster_grid": s2.upstream("raster_grid", [west_cell, east_cell]),
    }
    return dict(
        items=items,
        bodies=bodies,
        upstreams=upstreams,
        ids={
            "region": region.id,
            "park": park.id,
            "west": west_cell.id,
            "east": east_cell.id,
        },
    )


def _values(batch: CuratedWriteBatch) -> dict[tuple[Any, str], float | None]:
    return {
        (o.feature_id, o.attribute_key): o.value_numeric for o in batch.observations
    }


def test_composite_and_observations(tmp_path: Path, setup: dict[str, Any]) -> None:
    batch = GreennessLoader().derive(s2.context(tmp_path), setup["upstreams"])
    v, ids = _values(batch), setup["ids"]
    assert v[ids["park"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["park"], "ndvi_valid_share"] == pytest.approx(1.0)
    assert v[ids["park"], "ndvi_green"] == 1.0  # 2/3 >= 0.2
    assert v[ids["west"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["east"], "ndvi_mean"] == pytest.approx(1 / 6, abs=1e-3)
    assert v[ids["west"], "green_share"] == pytest.approx(1.0)
    assert v[ids["east"], "green_share"] == pytest.approx(0.0)
    assert v[ids["west"], "ndvi_valid_share"] == pytest.approx(1.0)
    assert v[ids["east"], "ndvi_valid_share"] == pytest.approx(1.0)
    assert v[ids["region"], "green_share"] == pytest.approx(0.5, abs=1e-3)
    assert len(batch.observations) == 10
    d = batch.details_json
    assert d["outcome"] == "ok" and d["crs"] == s2.CRS
    assert d["scene_ids"] == ["S2A_a", "S2B_b"]
    assert d["scenes_with_clear_pixels"] == 2
    assert d["clear_observations_median"] == 1.5  # west 1, east 2
    body = setup["bodies"][0]
    assert body["collections"] == ["sentinel-2-c1-l2a"]
    assert body["datetime"] == "2025-01-01T00:00:00Z/2026-01-01T00:00:00Z"
    assert body["query"] == {"eo:cloud_cover": {"lt": 90.0}}


def test_the_composite_is_reused_until_the_scene_list_changes(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    loader = GreennessLoader()
    first = loader.derive(s2.context(tmp_path), setup["upstreams"])
    again = loader.derive(s2.context(tmp_path), setup["upstreams"])
    assert again.details_json["composite_cache"] == "hit"
    assert _values(again) == _values(first)
    setup["items"].pop()  # one scene withdrawn from the catalogue
    changed = loader.derive(s2.context(tmp_path), setup["upstreams"])
    assert changed.details_json["composite_cache"] == "built"
    assert changed.details_json["scene_ids"] == ["S2B_b"]


def test_another_project_reads_the_images_the_first_downloaded(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    loader = GreennessLoader()
    first = loader.derive(
        s2.context(tmp_path / "one", cache_dir=shared), setup["upstreams"]
    )
    _blank_the_bands(setup["items"])
    second = loader.derive(
        s2.context(tmp_path / "two", cache_dir=shared), setup["upstreams"]
    )
    assert second.details_json["composite_cache"] == "built"
    assert _values(second) == _values(first)


def _blank_the_bands(items: list[dict[str, Any]]) -> None:
    """Were the bands downloaded again, they would hold nothing."""
    for item in items:
        for band in ("nir", "red"):
            with rasterio.open(item["assets"][band]["href"], "r+") as dst:
                dst.write(np.zeros((s2.SIZE, s2.SIZE), np.uint16), 1)


def test_a_repaired_composite_reads_the_images_already_kept(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """Green space off for a run, or a year and back, prunes the composite; the run
    that wants it again repairs it with ``force_refresh``. That rebuilds an output, it
    asks for no fresher bytes."""
    shared = tmp_path / "cache"
    loader = GreennessLoader()
    first = loader.derive(s2.context(tmp_path, cache_dir=shared), setup["upstreams"])
    _blank_the_bands(setup["items"])
    repair = s2.context(tmp_path, cache_dir=shared).model_copy(
        update={"force_refresh": True}
    )
    rebuilt = loader.derive(repair, setup["upstreams"])
    assert rebuilt.details_json["composite_cache"] == "forced"
    assert _values(rebuilt) == _values(first)


def test_a_forced_redownload_goes_back_to_the_files(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    loader = GreennessLoader()
    loader.derive(s2.context(tmp_path, cache_dir=shared), setup["upstreams"])
    _blank_the_bands(setup["items"])
    fresh = s2.context(tmp_path, cache_dir=shared).model_copy(
        update={"force_refresh": True, "source_update_mode": "force_redownload"}
    )
    assert (
        loader.derive(fresh, setup["upstreams"]).details_json["outcome"]
        == "no_clear_pixel"
    )


def test_a_store_that_cannot_open_costs_the_run_nothing(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    shared = tmp_path / "cache"
    shared.mkdir()
    (shared / "imagery").write_text("a file where the store's directory goes")
    batch = GreennessLoader().derive(
        s2.context(tmp_path, cache_dir=shared), setup["upstreams"]
    )
    assert batch.details_json["outcome"] == "ok"


def test_caching_off_keeps_no_images(tmp_path: Path, setup: dict[str, Any]) -> None:
    ctx = s2.context(tmp_path).model_copy(update={"cache_enabled": False})
    assert GreennessLoader().derive(ctx, setup["upstreams"]).observations
    assert not list(tmp_path.rglob("blocks.sqlite"))


def test_a_reused_run_keeps_the_composite(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """A reused run never opens the composite. Its manifest's proof is the access
    that keeps it from the pruning at the run's end, which would otherwise delete it,
    and the next change of open spaces would download a year of images again."""
    catalog = tmp_path / "global.sqlite"
    ctx = s2.context(tmp_path, cache_catalog_path=catalog)
    batch = GreennessLoader().derive(ctx, setup["upstreams"])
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


def test_no_scene_writes_no_observation(tmp_path: Path, setup: dict[str, Any]) -> None:
    setup["items"].clear()
    batch = GreennessLoader().derive(s2.context(tmp_path), setup["upstreams"])
    assert batch.observations == []
    assert batch.details_json["outcome"] == "no_scenes"
