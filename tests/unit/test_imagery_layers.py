"""A stored raster layer: its file with ``meta.json``, its sentinel, its reading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from ghsci.loaders.builtins import _imagery_layers as layers
from ghsci.loaders.builtins._imagery_layers import Layer
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

KEY = "k" * 64
TYPE_ID = FeatureTypeId(UUID(int=7))
GRID = {
    "crs": s2.CRS,
    "west": 0.0,
    "north": 160.0,
    "res": 40.0,
    "width": 4,
    "height": 4,
}


def _build(ctx: LoaderContext, calls: list[int] | None = None) -> Any:
    def build(staging: Path) -> dict[str, Any]:
        if calls is not None:
            calls.append(1)
        with rasterio.open(
            staging / "x.tif",
            "w",
            driver="GTiff",
            width=4,
            height=4,
            count=2,
            dtype="float32",
            crs=s2.CRS,
            transform=from_origin(0, 160, 40, 40),
        ) as dst:
            dst.write(np.full((4, 4), 0.5, np.float32), 1)
            dst.write(np.full((4, 4), 3, np.float32), 2)
        return {"scenes_with_clear_pixels": 2}

    return layers.build_layer(
        ctx,
        namespace="x",
        key=KEY,
        tifs=("x.tif",),
        bands=["ndvi", "ndvi_count"],
        grid=GRID,
        scene_ids=["a", "b"],
        build=build,
        artifact_kind="test_layer",
        producer="tests",
        producer_version="1",
        input_manifest={"scene_ids": ["a", "b"]},
    )


def _batch(ctx: LoaderContext, *, built: bool = True, **run: Any) -> CuratedWriteBatch:
    return layers.layer_batch(
        ctx,
        feature_type_id=TYPE_ID,
        type_slug="x_type",
        geometry=s2.utm_box(0, 400),
        cached=_build(ctx) if built else None,
        tifs=("x.tif",),
        run={"period": ["2025-01-01", "2026-01-01"]} | run,
        details={"outcome": "ok"},
    )


def _sentinel(ctx: LoaderContext, *, built: bool = True, **run: Any) -> FeatureWrite:
    (sentinel,) = _batch(ctx, built=built, **run).features
    return sentinel


def test_a_layer_loader_writes_its_feature_and_declares_its_file(
    tmp_path: Path,
) -> None:
    batch = _batch(s2.context(tmp_path))
    (artifact,) = batch.required_artifacts
    assert sorted(m.member_name for m in artifact.members) == ["meta.json", "x.tif"]
    assert batch.details_json == {"outcome": "ok"}
    # no file, nothing to keep
    assert _batch(s2.context(tmp_path), built=False).required_artifacts == []


def test_a_built_layer_keeps_its_facts_beside_the_file(tmp_path: Path) -> None:
    cached = _build(s2.context(tmp_path))
    meta = json.loads((cached.root_path / "meta.json").read_text())
    assert meta["scenes_with_clear_pixels"] == 2
    assert meta["bands"] == ["ndvi", "ndvi_count"]
    assert meta["size_bytes"] == (cached.root_path / "x.tif").stat().st_size


def test_a_found_layer_writes_the_sentinel_of_the_built_one(tmp_path: Path) -> None:
    # one context: each draws a source id, and the feature's id derives from it
    ctx, calls = s2.context(tmp_path), []
    _build(ctx, calls)
    first, again = _sentinel(ctx), _sentinel(ctx)
    assert calls == [1]
    assert again.attributes_json == first.attributes_json
    assert again.attributes_json["scenes_with_clear_pixels"] == 2
    assert again.id == first.id
    assert again.geometry_wkb_hex == first.geometry_wkb_hex


def test_sentinel_attributes_are_what_json_gives_back(tmp_path: Path) -> None:
    attrs = _sentinel(s2.context(tmp_path)).attributes_json
    assert json.loads(json.dumps(attrs)) == attrs
    assert Path(attrs["path"]).name == "x.tif" and Path(attrs["path"]).exists()


def test_no_layer_gives_a_sentinel_without_a_file(tmp_path: Path) -> None:
    attrs = _sentinel(
        s2.context(tmp_path), built=False, reason="no_scenes"
    ).attributes_json
    assert attrs["path"] is None and attrs["grid"] is None
    assert attrs["layer_key"] is None and attrs["size_bytes"] is None
    assert attrs["reason"] == "no_scenes"
    assert attrs["period"] == ["2025-01-01", "2026-01-01"]


def _row(write: FeatureWrite) -> Any:
    row = s2.feature(write.type_slug, write.source_record_ref or "", s2.utm_box(0, 400))
    return row.model_copy(update={"attributes_json": write.attributes_json})


def test_a_layer_is_read_back_by_band_name(tmp_path: Path) -> None:
    sentinel = _sentinel(s2.context(tmp_path))
    layer = Layer.from_upstream(s2.upstream("x", [_row(sentinel)]), "x_type")
    assert layer.band("ndvi").shape == (4, 4) and layer.band("ndvi")[0, 0] == 0.5
    assert layer.count("ndvi")[0, 0] == 3
    assert layer.key == KEY and layer.path is not None and layer.path.name == "x.tif"
    assert layer.meta["scene_ids"] == ["a", "b"]


def test_an_upstream_without_its_sentinel_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="x_type"):
        Layer.from_upstream(s2.upstream("x", []), "x_type")


def test_a_fact_json_cannot_hold_stops_before_the_build(tmp_path: Path) -> None:
    """After it, a whole composite would be built and thrown away on every run."""
    built: list[int] = []

    def build(staging: Path) -> dict[str, Any]:
        built.append(1)
        return {}

    with pytest.raises(TypeError, match="JSON"):
        layers.build_layer(
            s2.context(tmp_path),
            namespace="x_layer",
            key=KEY,
            tifs=("x.tif",),
            bands=["ndvi", "ndvi_count"],
            grid=GRID | {"width": np.int64(4)},
            scene_ids=[],
            build=build,
            artifact_kind="test_layer",
            producer="tests",
            producer_version="1",
            input_manifest={},
        )
    assert built == []


def test_a_layer_says_where_its_pixels_are_and_what_it_stands_for(
    tmp_path: Path,
) -> None:
    layer = Layer(meta=_sentinel(s2.context(tmp_path)).attributes_json)
    assert layer.period == ["2025-01-01", "2026-01-01"]
    assert (layer.profile["width"], layer.profile["height"]) == (4, 4)
    assert layer.profile["crs"].to_string() == s2.CRS


def test_one_file_layers_are_unchanged(tmp_path: Path) -> None:
    # the attributes feed downstream reuse keys: a new key recomputes every project
    attrs = _sentinel(s2.context(tmp_path)).attributes_json
    assert sorted(attrs) == [
        "bands",
        "grid",
        "layer_key",
        "path",
        "period",
        "scene_ids",
        "scenes_with_clear_pixels",
        "size_bytes",
    ]
    assert Path(attrs["path"]).name == "x.tif"


def _two_grids(staging: Path) -> dict[str, Any]:
    for name in ("cells", "lattice"):
        with rasterio.open(
            staging / f"{name}.tif",
            "w",
            driver="GTiff",
            width=2,
            height=2,
            count=1,
            dtype="float64",
            crs=s2.CRS,
            transform=from_origin(0, 80, 40, 40),
        ) as dst:
            dst.write(np.full((2, 2), 1.0), 1)
    return {}


def test_a_layer_holds_several_files(tmp_path: Path) -> None:
    ctx = s2.context(tmp_path)
    tifs = ("cells.tif", "lattice.tif")
    cached = layers.build_layer(
        ctx,
        namespace="x",
        key=KEY,
        tifs=tifs,
        bands=["lst"],
        grid={"cells": GRID, "lattice": GRID},
        scene_ids=[],
        build=_two_grids,
        artifact_kind="test_layer",
        producer="tests",
        producer_version="1",
        input_manifest={},
    )
    assert all((cached.root_path / t).exists() for t in tifs)
    batch = layers.layer_batch(
        ctx,
        feature_type_id=TYPE_ID,
        type_slug="x_type",
        geometry=s2.utm_box(0, 400),
        cached=cached,
        tifs=tifs,
        run={},
        details={},
    )
    (artifact,) = batch.required_artifacts
    assert sorted(m.member_name for m in artifact.members) == [
        "cells.tif",
        "lattice.tif",
        "meta.json",
    ]
    (sentinel,) = batch.features
    layer = Layer(meta=sentinel.attributes_json)
    assert layer.path == cached.root_path / "cells.tif"
    assert layer.file("lattice") == cached.root_path / "lattice.tif"
    assert "paths" not in sentinel.attributes_json
    meta = json.loads((cached.root_path / "meta.json").read_text())
    assert meta["size_bytes"] == sum(
        (cached.root_path / t).stat().st_size for t in tifs
    )
