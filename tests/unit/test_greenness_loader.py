"""GreennessLoader on two synthetic Sentinel-2 scenes served by a fake STAC API."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import shapely.wkb

from ghsci.loaders.builtins.greenness import GreennessLoader
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureRow
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


def _feature(slug: str, ref: str, geometry: Any) -> FeatureRow:
    return FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug=slug,
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(geometry).hex().upper(),
        name=None,
        source_record_ref=ref,
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )


def _upstream(role: str, features: list[FeatureRow]) -> LoaderRunResult:
    return LoaderRunResult(
        loader_cls=type(f"Fake{role}", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role=role,
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": features},
    )


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    items = s2.scenes(tmp_path)
    bodies: list[dict] = []
    monkeypatch.setattr(httpx, "post", s2.fake_search(items, bodies))
    region = _feature("region", "project_region", s2.utm_box(0, 400))
    park = _feature("open_space", "open_space_1", s2.utm_box(50, 150))
    west_cell = _feature("grid_cell", "px_0_0", s2.utm_box(0, 200))
    east_cell = _feature("grid_cell", "px_0_1", s2.utm_box(200, 400))
    upstreams = {
        "region": _upstream("region", [region]),
        "open_space": _upstream("open_space", [park]),
        "raster_grid": _upstream("raster_grid", [west_cell, east_cell]),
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


def _ctx(tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params={"year": 2025},
        started_at=datetime.now(UTC),
    )


def _values(batch: CuratedWriteBatch) -> dict[tuple[Any, str], float | None]:
    return {
        (o.feature_id, o.attribute_key): o.value_numeric for o in batch.observations
    }


def test_composite_and_observations(tmp_path: Path, setup: dict[str, Any]) -> None:
    batch = GreennessLoader().derive(_ctx(tmp_path), setup["upstreams"])
    v, ids = _values(batch), setup["ids"]
    assert v[ids["park"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["park"], "ndvi_valid_share"] == pytest.approx(1.0)
    assert v[ids["park"], "ndvi_green"] == 1.0  # 2/3 >= 0.2
    assert v[ids["west"], "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[ids["east"], "ndvi_mean"] == pytest.approx(1 / 6, abs=1e-3)
    assert v[ids["west"], "green_share"] == pytest.approx(1.0)
    assert v[ids["east"], "green_share"] == pytest.approx(0.0)
    assert v[ids["region"], "green_share"] == pytest.approx(0.5, abs=1e-3)
    assert len(batch.observations) == 8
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
    first = loader.derive(_ctx(tmp_path), setup["upstreams"])
    again = loader.derive(_ctx(tmp_path), setup["upstreams"])
    assert again.details_json["composite_cache"] == "hit"
    assert _values(again) == _values(first)
    setup["items"].pop()  # one scene withdrawn from the catalogue
    changed = loader.derive(_ctx(tmp_path), setup["upstreams"])
    assert changed.details_json["composite_cache"] == "built"
    assert changed.details_json["scene_ids"] == ["S2B_b"]


def test_no_scene_writes_no_observation(tmp_path: Path, setup: dict[str, Any]) -> None:
    setup["items"].clear()
    batch = GreennessLoader().derive(_ctx(tmp_path), setup["upstreams"])
    assert batch.observations == []
    assert batch.details_json["outcome"] == "no_scenes"
