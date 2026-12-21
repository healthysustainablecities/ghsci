"""What a publication writes for the map (ADR 0027, ADR 0028 decision 11).

A seeded city: the real region and grid loaders, with an edge-effect buffer, so the
grid holds a ring of cells outside the reporting scope; then published grid result
sets for each block rule, and one whose only values sit in the ring.
"""

from __future__ import annotations

import errno
import json
import os
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rasterio

from ghsci.api.layers_service import (
    MaterializedLayersManifest,
    build_layers_manifest,
    served_manifest,
)
from ghsci.indicators.reporting_scope import reporting_scope_feature_ids
from ghsci.loaders import LoaderRunner
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration import rasters
from ghsci.orchestration.rasters import (
    COMPOSITE_KEY,
    RasterKeys,
    attribute_raster_key,
    composite_raster_key,
    current_raster_keys,
    prune_rasters,
    publish_rasters,
    raster_files,
    rasters_dir,
    recorded_layers,
)
from ghsci.spatial.value_raster import (
    RasterFiles,
    raster_facts,
    render_tile,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IndicatorResultGenerationId,
    ProjectId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import CONTRACT_BACKENDS, open_backend, open_project
from tests._support.grid import write_layer
from tests._support.indicator_results import (
    complete_on_grid,
    raster_key,
    stored_flags,
    stored_values,
)
from tests._support.real_chain import seed_real_chain_backend, write_population_raster
from tests._support.value_tiles import cell_pixel, decode_tile

pytestmark = pytest.mark.integration

_NOW = datetime.now(UTC)
_MODE = "ghsci_pedestrian"
# name -> (a registered grid indicator, its block rule)
_RULES = {
    "t_count": ("grid_intersection_count", "peak"),
    "t_weighted": ("local_walkability", "weighted"),
    "t_mean": ("grid_intersections_per_sqkm", "mean"),
    "t_ring_only": ("grid_area_sqkm", "mean"),
}


@pytest.fixture(params=CONTRACT_BACKENDS)
def city(request: Any, tmp_path: Path) -> Iterator[dict[str, Any]]:
    with open_backend(request.param, tmp_path / "home") as backend:
        project = open_project(backend, ProjectId(uuid4()))
        pb = project.backend
        _seed_grid(pb, tmp_path)
        sets = _seed_results(pb)
        yield {
            "backend": backend,
            "project_id": project.project_id,
            "pb": pb,
            "sets": sets,
            "root": backend.project_lifecycle.artifacts_dir(project.project_id),
        }


def _seed_grid(pb: Any, tmp_path: Path) -> None:
    raster = str(
        write_population_raster(
            tmp_path / "pop.tif", shape=(20, 20), origin=(0.0, 1.0), pixel=0.05
        )
    )
    seeded = seed_real_chain_backend(pb)
    LoaderRunner(
        project_backend=pb,
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
    ).run(
        [RegionLoader, RasterGridLoader],
        sources={
            "region": seeded["region_src"],
            "raster_grid": seeded["raster_grid_src"],
        },
        params_by_role={
            "region": {
                "bounds": {"bbox": (0.2, 0.2, 0.3, 0.3)},
                "feature_type_id": str(seeded["region_ftype"]),
                "buffer_m": 3000.0,
            },
            "raster_grid": {
                "feature_type_id": str(seeded["grid_ftype"]),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
                "source_path": raster,
                "grid_method": "metric_regular",
                "grid_size_m": 1000.0,
                "region_record_ref": "project_region_buffered",
                "analysis_region_record_ref": "project_region",
                "value_semantics": "count",
                "nodata_policy": "zero",
            },
        },
    )


def _seed_results(pb: Any) -> dict[str, Any]:
    """A published set per name: each in-scope cell its index (the first one none),
    each ring cell 1000; ``t_ring_only`` has ring values only."""
    cells = sorted(pb.feature.list_current_feature_ids(feature_type_slug="grid_cell"))
    scope = reporting_scope_feature_ids(pb, "grid_cell")
    assert scope is not None and 0 < len(scope) < len(cells)
    sets: dict[str, Any] = {}
    for name, (slug, _) in _RULES.items():
        rs = _result_set(pb, slug, name)
        values = {
            fid: (
                1000.0
                if fid not in scope
                else None
                if name == "t_ring_only" or i == 0
                else float(i)
            )
            for i, fid in enumerate(cells)
        }
        complete_on_grid(pb, rs, values)
        sets[name] = rs
    _publish(pb, list(sets.values()))
    return sets


def _result_set(pb: Any, slug: str, name: str) -> Any:
    return pb.indicator_result.open_result_set(
        indicator_slug=slug,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode=_MODE,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint=f"fp-{name}",
        code_version="v1",
    ).id


def _publish(pb: Any, result_sets: list[Any]) -> None:
    pb.indicator_result.publish_generation(
        generation_id=IndicatorResultGenerationId(uuid4()),
        scenario_id=None,
        network_mode=_MODE,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        result_set_ids=result_sets,
        published_at=_NOW,
    )


def _path(city: dict[str, Any], key: str | None) -> Path:
    """The record of a grid layer, or the link of a composite."""
    assert key is not None
    suffix = "tif" if COMPOSITE_KEY.fullmatch(key) else "json"
    return rasters_dir(city["root"]) / f"{key}.{suffix}"


def _on_disk(root: Path) -> set[str]:
    """The keys with a file: the scope masks are no layer's."""
    return {
        path.stem
        for path in rasters_dir(root).iterdir()
        if not path.name.endswith(".scope.tif")
    }


def _files(city: dict[str, Any], key: str | None) -> RasterFiles:
    assert key is not None
    files = raster_files(city["root"], key)
    assert files is not None
    return files


def _drawn(city: dict[str, Any], key: str | None) -> dict[Any, float]:
    """What the map draws at each current square from ``exact_zoom``: the pixel of
    the tile over its centre, decoded; NaN for no data."""
    pb, files = city["pb"], _files(city, key)
    facts = raster_facts(files)
    grid = pb.grid_layers.grid()
    assert facts is not None and grid is not None
    attribute = pb.feature.list_current_feature_attribute
    rows = attribute(feature_type_slug="grid_cell", attribute_key="row")
    cols = attribute(feature_type_slug="grid_cell", attribute_key="col")
    tiles: dict[tuple[int, int], np.ndarray] = {}
    out = {}
    for fid, row in rows.items():
        tile, pixel = cell_pixel(
            grid.lattice, int(row), int(cols[fid]), facts.exact_zoom
        )
        if tile not in tiles:
            png = render_tile(files, facts, facts.exact_zoom, *tile)
            tiles[tile] = (
                np.full((256, 256), np.nan) if png is None else decode_tile(png, facts)
            )
        out[fid] = float(tiles[tile][pixel])
    return out


def test_each_grid_result_set_gets_one_record_named_by_its_key(
    city: dict[str, Any],
) -> None:
    """And no copy of its values: the record names the stored layers."""
    pb, sets = city["pb"], city["sets"]
    keys = publish_rasters(pb, city["root"]).keys

    assert keys == _grid_keys(city) == _on_disk(city["root"])
    people = pb.grid_layers.digest("population_total")
    [mask] = rasters_dir(city["root"]).glob("*.tif")
    grid = pb.grid_layers.grid()
    for slug in ("t_count", "t_weighted", "t_mean"):
        record = json.loads(_path(city, raster_key(pb, sets[slug])).read_text())
        assert record == {
            "value": pb.indicator_result.get_result_set(sets[slug]).grid_layer_digest,
            "rule": _RULES[slug][1],
            "people": people if slug == "t_weighted" else None,
            "scope": mask.name.removesuffix(".scope.tif"),
            "grid": grid.grid_digest,
        }
    population = _path(city, attribute_raster_key(pb, "population_total", "peak"))
    record = json.loads(population.read_text())
    assert (record["value"], record["rule"]) == (people, "peak")
    with rasterio.open(mask) as src:
        assert src.dtypes == ("uint8",) and src.block_shapes[0] == (256, 256)
        assert set(np.unique(src.read(1))) == {0, 1}


def test_the_map_draws_the_squares_in_scope_that_have_a_value(
    city: dict[str, Any],
) -> None:
    publish_rasters(city["pb"], city["root"])
    scope = reporting_scope_feature_ids(city["pb"], "grid_cell")
    assert scope is not None

    for slug in ("t_mean", "t_count", "t_weighted"):
        stored = stored_values(city["pb"], city["sets"][slug])
        drawn = _drawn(city, raster_key(city["pb"], city["sets"][slug]))
        assert len(drawn) == len(stored) > len(scope)
        for fid, value in drawn.items():
            if fid in scope and stored.get(fid) is not None:
                assert value == pytest.approx(stored[fid], abs=1e-3)
            else:
                assert np.isnan(value), fid


def test_a_flagged_value_is_drawn(city: dict[str, Any]) -> None:
    pb = city["pb"]
    scope = sorted(reporting_scope_feature_ids(pb, "grid_cell") or ())
    flags = {scope[0]: "suspect", scope[1]: "low_coverage"}
    rs = _result_set(pb, "grid_area_sqkm", "flagged")
    complete_on_grid(pb, rs, {fid: float(i) for i, fid in enumerate(scope)}, flags)
    _publish(pb, [rs])
    assert set(stored_flags(pb, pb.indicator_result.get_result_set(rs)).values()) == {
        "ok",
        "suspect",
        "low_coverage",
    }
    publish_rasters(pb, city["root"])

    drawn = _drawn(city, raster_key(pb, rs))

    for i, fid in enumerate(scope):
        assert drawn[fid] == pytest.approx(i, abs=1e-3)


def test_an_existing_file_is_not_rewritten(city: dict[str, Any]) -> None:
    first = publish_rasters(city["pb"], city["root"]).keys
    stamps = {key: os.stat(_path(city, key)).st_mtime_ns for key in first}

    second = publish_rasters(city["pb"], city["root"]).keys

    assert second == first
    assert {key: os.stat(_path(city, key)).st_mtime_ns for key in second} == stamps


def test_a_layer_with_no_finite_value_writes_no_file(city: dict[str, Any]) -> None:
    keys = publish_rasters(city["pb"], city["root"]).keys

    key = raster_key(city["pb"], city["sets"]["t_ring_only"])
    assert key not in keys
    assert not _path(city, key).exists()


def test_a_stored_heat_input_gets_a_record_of_its_mean(city: dict[str, Any]) -> None:
    """Each stored grid layer of the registry, by its own rule; one the project does
    not have gets none."""
    pb = city["pb"]
    before = publish_rasters(pb, city["root"]).keys
    cells = pb.feature.list_current_feature_ids(feature_type_slug="grid_cell")
    write_layer(pb, "pop_density", {fid: float(i) for i, fid in enumerate(cells)})

    published = publish_rasters(pb, city["root"])

    key = attribute_raster_key(pb, "pop_density", "mean")
    assert published == RasterKeys(before | {key}, complete=True)
    assert current_raster_keys(pb).keys >= published.keys
    assert json.loads(_path(city, key).read_text())["rule"] == "mean"
    assert attribute_raster_key(pb, "pop_density", "peak") != key
    assert attribute_raster_key(pb, "lcz_rank", "mean") is None


_LAYER_KEY = "ab" * 32


def _seed_composite(
    city: dict[str, Any], feature_type: str = "ndvi_year", **attributes: Any
) -> Path:
    """A ``feature_type`` layer's file and sentinel feature (``attributes`` over the
    sentinel's own); the file's path."""
    pb, root = city["pb"], city["root"]
    loader_file = root / feature_type / feature_type / _LAYER_KEY[:16] / "ndvi.tif"
    loader_file.parent.mkdir(parents=True)
    with rasterio.open(
        loader_file,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=2,
        dtype="float32",
        crs="EPSG:32631",
        transform=rasterio.transform.from_origin(0, 0, 10, 10),
    ) as dst:
        dst.write(np.ones((2, 2, 2), dtype=np.float32))
    [cell] = pb.feature.list_current_features(feature_type_slug="grid_cell", limit=1)
    ftype = pb.feature_type.upsert_feature_type(
        type_slug=feature_type, name=feature_type, geometry_family="polygon"
    )
    facts = {
        "path": str(loader_file),
        "layer_key": _LAYER_KEY,
        "bands": ["ndvi_count", "ndvi"],
    }
    pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug=feature_type,
                source_id=cell.source_id,
                ingestion_run_id=cell.ingestion_run_id,
                geometry_wkb_hex=cell.geometry_wkb_hex,
                source_record_ref=feature_type,
                attributes_json={
                    k: v for k, v in (facts | attributes).items() if v is not None
                },
                valid_from=_NOW,
            )
        ]
    )
    return loader_file


def _grid_keys(city: dict[str, Any]) -> set[str | None]:
    return {
        raster_key(city["pb"], city["sets"][slug])
        for slug in ("t_count", "t_weighted", "t_mean")
    } | {attribute_raster_key(city["pb"], "population_total", "peak")}


def test_composite_band_is_a_hard_link(city: dict[str, Any]) -> None:
    loader_file = _seed_composite(city)

    keys = publish_rasters(city["pb"], city["root"]).keys

    key = composite_raster_key(_LAYER_KEY, 2)
    assert key in keys
    linked = _path(city, key)
    assert os.stat(linked).st_ino == os.stat(loader_file).st_ino


def test_each_band_the_map_shows_of_one_composite_is_a_link(
    city: dict[str, Any],
) -> None:
    """Two layers of one feature type are two bands of one file."""
    loader_file = _seed_composite(city, "landsat_hot_season", bands=["lst", "albedo"])

    keys = publish_rasters(city["pb"], city["root"]).keys

    links = {composite_raster_key(_LAYER_KEY, band) for band in (1, 2)}
    assert keys == _grid_keys(city) | links
    for key in links:
        assert _path(city, key).samefile(loader_file)


def test_a_broken_composite_never_blocks_the_grid(city: dict[str, Any]) -> None:
    _seed_composite(city, bands=None)  # a sentinel that lacks ``bands``

    keys = publish_rasters(city["pb"], city["root"]).keys

    assert keys == _grid_keys(city)
    assert _on_disk(city["root"]) == keys


def test_a_failed_link_never_blocks_the_grid(
    city: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_composite(city)

    def other_filesystem(source: Any, destination: Any) -> None:
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(os, "link", other_filesystem)

    keys = publish_rasters(city["pb"], city["root"]).keys

    assert keys == _grid_keys(city)
    assert _on_disk(city["root"]) == keys


def test_a_failed_grid_raster_never_blocks_the_others(
    city: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = raster_key(city["pb"], city["sets"]["t_mean"])
    write = rasters._write_record

    def failing(path: Path, *args: Any) -> None:
        if path.stem == broken:
            raise OSError("disk full")
        write(path, *args)

    monkeypatch.setattr(rasters, "_write_record", failing)

    keys = publish_rasters(city["pb"], city["root"]).keys

    assert keys == _grid_keys(city) - {broken}
    assert _on_disk(city["root"]) == keys


def test_key_changes_with_format_version(
    city: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    rsid = city["sets"]["t_mean"]
    before = raster_key(city["pb"], rsid)
    population = attribute_raster_key(city["pb"], "population_total", "peak")

    composite = composite_raster_key(_LAYER_KEY, 2)

    monkeypatch.setattr(
        rasters, "RASTER_FORMAT_VERSION", rasters.RASTER_FORMAT_VERSION + 1
    )

    assert composite_raster_key(_LAYER_KEY, 2) != composite
    assert raster_key(city["pb"], rsid) != before
    assert attribute_raster_key(city["pb"], "population_total", "peak") != population


def _served(city: dict[str, Any], **kwargs: Any) -> Any:
    return served_manifest(
        build_layers_manifest(city["pb"], project_id=city["project_id"], **kwargs),
        artifact_root=city["root"],
    )


def test_population_and_composites_carry_tilejson_urls(city: dict[str, Any]) -> None:
    _seed_composite(city)
    publish_rasters(city["pb"], city["root"])
    pid = city["project_id"]

    manifest = _served(city)

    by_id = {entry.id: entry for entry in manifest.layers}
    population = attribute_raster_key(city["pb"], "population_total", "peak")
    composite = composite_raster_key(_LAYER_KEY, 2)  # ``ndvi``, the band shown
    assert by_id["population"].raster_url == (
        f"/api/v1/projects/{pid}/rasters/{population}.json"
    )
    assert by_id["ndvi_year"].raster_url == (
        f"/api/v1/projects/{pid}/rasters/{composite}.json"
    )


def test_a_scenario_manifest_lists_no_raster_layer(city: dict[str, Any]) -> None:
    """The rasters are the baseline's (scenarios are parked): a scenario's map has
    no Population or composite to draw, so it does not list them."""
    _seed_composite(city)
    publish_rasters(city["pb"], city["root"])
    scenario_id = city["pb"].scenario.create_scenario(
        project_id=city["project_id"],
        name="s",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )

    manifest = _served(city, scenario_id=scenario_id)

    ids = {entry.id for entry in manifest.layers}
    assert "region" in ids
    assert not {"population", "ndvi_year"} & ids
    assert all(entry.raster_url is None for entry in manifest.layers)


def test_a_cached_manifest_serves_the_rasters_on_disk(city: dict[str, Any]) -> None:
    """The manifest cache is keyed by data-prep generation, but rasters land and go
    under it: an indicator-only run publishes them, a prune removes them. The cached
    manifest needs no project DB to follow them, so it does while a run holds it."""
    _seed_composite(city)
    root, pid = city["root"], city["project_id"]
    cached = MaterializedLayersManifest.model_validate(
        build_layers_manifest(city["pb"], project_id=pid).model_dump(mode="json")
    )

    def urls() -> dict[str, str | None]:
        served = served_manifest(cached, artifact_root=root)
        return {layer.id: layer.raster_url for layer in served.layers}

    # nothing written yet: Population listed without a URL, the composite not
    assert urls() == {"region": None, "population": None}
    keys = publish_rasters(city["pb"], city["root"]).keys
    population = attribute_raster_key(city["pb"], "population_total", "peak")
    composite = composite_raster_key(_LAYER_KEY, 2)
    assert urls() == {
        "region": None,
        "population": f"/api/v1/projects/{pid}/rasters/{population}.json",
        "ndvi_year": f"/api/v1/projects/{pid}/rasters/{composite}.json",
    }

    assert population is not None
    prune_rasters(root, RasterKeys(keys - {population, composite}, complete=True))
    assert urls() == {"region": None, "population": None}


def _workspace(city: dict[str, Any], tmp_path: Path) -> Callable[..., Any]:
    """Reads the workspace of the city, its data preparation published once:
    ``readable=False`` as while a run holds the project DB."""
    from ghsci.api import workspace
    from ghsci.testing import make_project_config
    from tests._support.workflow_plane import (
        attach_workflow_plane,
        make_control_plane,
        publish_data_preparation,
        register_project,
    )

    plane = make_control_plane(tmp_path)
    pid = ProjectId(city["project_id"])
    register_project(plane, pid)
    snapshot = plane.project_config.create_snapshot(
        pid, make_project_config(), source="api", code_version="t"
    )
    publish_data_preparation(plane, str(pid), config_snapshot_id=str(snapshot.id))
    app = attach_workflow_plane(SimpleNamespace(state=SimpleNamespace()))

    def read(*, readable: bool = True) -> Any:
        return workspace.build_workspace_manifest(
            backend=city["backend"],
            control_plane=plane,
            registry=app.state.phase_registry,
            project_id=pid,
            project_backend_factory=(lambda: city["pb"]) if readable else None,
            artifact_root=city["root"],
        )

    return read


def _map_indicators(city: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    """The workspace's map indicators, one computed descriptor per seeded set, by
    the name it was seeded under."""
    manifest = _workspace(city, tmp_path)()
    by_slug = {item.slug: item for item in manifest.map_indicators.items}
    return {name: by_slug[slug] for name, (slug, _) in _RULES.items()}


def test_grid_indicator_descriptor_carries_raster_url_when_file_exists(
    city: dict[str, Any], tmp_path: Path
) -> None:
    publish_rasters(city["pb"], city["root"])

    items = _map_indicators(city, tmp_path)

    pid = city["project_id"]
    for slug in ("t_count", "t_weighted", "t_mean"):
        key = raster_key(city["pb"], city["sets"][slug])
        assert items[slug].raster_url == f"/api/v1/projects/{pid}/rasters/{key}.json"
    # a layer with no finite in-scope value has a key and no file
    assert items["t_ring_only"].raster_url is None


def test_descriptor_has_no_raster_url_before_the_file_exists(
    city: dict[str, Any], tmp_path: Path
) -> None:
    items = _map_indicators(city, tmp_path)

    assert {item.raster_url for item in items.values()} == {None}


def test_runs_publish_rasters_after_data_preparation_and_indicators(
    plane: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And each run removes the superseded files, the map's and the grid's."""
    from ghsci.settings import RegionFromBounds
    from ghsci.testing import make_population_source, make_project_config
    from tests._support.control_plane import seed_project
    from tests._support.duckdb_backend import duckdb_backend
    from tests._support.progress import plane_progress
    from tests._support.real_chain import build_real_orchestrator

    project_id = ProjectId(uuid4())
    config = make_project_config(
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(),
    )
    seed_project(plane.project_config, project_id, config)
    snap = plane.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    with duckdb_backend(tmp_path) as global_backend:
        root = global_backend.project_lifecycle.artifacts_dir(project_id)
        pb = global_backend.open_project_backend(project_id)
        seeded = seed_real_chain_backend(pb)
        raster = write_population_raster(
            tmp_path / "pop.tif", shape=(20, 20), origin=(0.0, 1.0), pixel=0.05
        )

        def run(*, with_indicator: bool) -> None:
            outcome = build_real_orchestrator(
                global_backend=plane_progress(plane, project_id),
                project_backend=pb,
                project_id=project_id,
                config_snapshot_id=snap.id,
                seeded=seeded,
                raster_path=raster,
                scratch_dir=tmp_path / "scratch",
                with_indicator=with_indicator,
                artifact_dir=root,
            ).run()
            assert outcome.status == "succeeded"

        run(with_indicator=False)
        population = attribute_raster_key(pb, "population_total", "peak")
        assert _on_disk(root) == {population}

        stale = rasters_dir(root) / f"{'0' * 64}.json"
        stale.write_text(_record(value="0" * 64))
        grid_dir = global_backend.project_lifecycle.grid_dir(project_id)
        orphan = grid_dir / f"{'0' * 64}.tif"
        orphan.write_bytes(b"superseded")

        run(with_indicator=True)
        assert not stale.exists() and not orphan.exists()
        grid_sets = [
            s
            for s in pb.indicator_result.current_succeeded_sets_by_slug(
                network_mode=None
            ).values()
            if pb.indicator_catalog.get(s.indicator_slug).result_grain == "grid_cell"
        ]
        assert grid_sets
        for result_set in grid_sets:
            assert _path({"root": root}, raster_key(pb, result_set.id)).exists()

        def unreadable(*_: Any) -> int:
            raise RuntimeError("no database")

        monkeypatch.setattr(pb.grid_layers, "prune", unreadable)
        run(with_indicator=False)  # succeeds


def _record(**fields: Any) -> str:
    record = dict.fromkeys(("value", "scope", "grid"), "3" * 64)
    return json.dumps(record | {"rule": "mean", "people": None} | fields)


def _stray_files(city: dict[str, Any]) -> tuple[Path, Path]:
    """What a superseded raster leaves, 1000 bytes with its mask, and the temporary
    file of a write that died."""
    directory = rasters_dir(city["root"])
    stale = directory / f"{'0' * 64}.json"
    stale.write_text(_record())
    mask = directory / f"{'3' * 64}.scope.tif"
    mask.write_bytes(b"x" * (1000 - stale.stat().st_size))
    leftover = directory / f".{'1' * 32}-{'2' * 64}.tif.tmp"
    leftover.write_bytes(b"y" * 10)
    return stale, leftover


def test_superseded_raster_is_pruned_after_rerun(city: dict[str, Any]) -> None:
    published = publish_rasters(city["pb"], city["root"])
    stale, leftover = _stray_files(city)

    assert prune_rasters(city["root"], published, dry_run=True) == 1010
    assert stale.exists() and leftover.exists()

    assert prune_rasters(city["root"], published) == 1010
    assert not stale.exists() and not leftover.exists()
    assert len(list(rasters_dir(city["root"]).glob("*.scope.tif"))) == 1
    assert _on_disk(city["root"]) == published.keys


def test_a_damaged_mask_is_written_again(city: dict[str, Any]) -> None:
    """Every layer of the grid is drawn through it."""
    keys = publish_rasters(city["pb"], city["root"]).keys
    [mask] = rasters_dir(city["root"]).glob("*.scope.tif")
    good = mask.read_bytes()
    mask.write_bytes(good[:60])

    assert publish_rasters(city["pb"], city["root"]).keys == keys
    assert mask.read_bytes() == good


def test_a_record_that_cannot_be_read_is_pruned(city: dict[str, Any]) -> None:
    published = publish_rasters(city["pb"], city["root"])
    record = _path(city, raster_key(city["pb"], city["sets"]["t_mean"]))
    good = record.read_bytes()
    record.write_bytes(good[:20])

    recorded_layers(city["root"])
    prune_rasters(city["root"], published)

    assert not record.exists()
    publish_rasters(city["pb"], city["root"])
    assert record.read_bytes() == good


def test_current_keys_cover_every_published_file(city: dict[str, Any]) -> None:
    _seed_composite(city)
    published = publish_rasters(city["pb"], city["root"])
    current = current_raster_keys(city["pb"])

    assert published.complete and current.complete
    assert published.keys <= current.keys


def test_pruning_a_composite_link_keeps_the_loader_file(city: dict[str, Any]) -> None:
    loader_file = _seed_composite(city)
    inode = os.stat(loader_file).st_ino
    keys = publish_rasters(city["pb"], city["root"]).keys
    link = _path(city, composite_raster_key(_LAYER_KEY, 2))
    assert link.exists()

    freed = prune_rasters(
        city["root"],
        RasterKeys(keys - {composite_raster_key(_LAYER_KEY, 2)}, complete=True),
    )

    assert not link.exists()
    assert freed == 0  # the loader's file still holds the bytes
    assert os.stat(loader_file).st_ino == inode


def test_a_failed_key_lookup_prunes_nothing(
    city: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A layer whose key cannot be found may still be current: the prune keeps
    every file rather than delete one the map draws."""
    _seed_composite(city)
    published = publish_rasters(city["pb"], city["root"]).keys
    stale, _ = _stray_files(city)
    catalog = city["pb"].indicator_catalog
    get = catalog.get

    def no_mean(slug: str) -> Any:
        if slug == _RULES["t_mean"][0]:
            raise RuntimeError("catalog unreadable")
        return get(slug)

    monkeypatch.setattr(catalog, "get", no_mean)

    assert prune_rasters(city["root"], current_raster_keys(city["pb"])) == 0
    assert prune_rasters(city["root"], publish_rasters(city["pb"], city["root"])) == 0
    assert published <= _on_disk(city["root"])
    assert stale.exists()


def test_a_failed_composite_lookup_prunes_nothing(
    city: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_composite(city)
    publish_rasters(city["pb"], city["root"])
    link = _path(city, composite_raster_key(_LAYER_KEY, 2))
    feature = city["pb"].feature
    list_current = feature.list_current_features

    def unreadable(**kwargs: Any) -> Any:
        if kwargs.get("feature_type_slug") == "ndvi_year":
            raise RuntimeError("feature table unreadable")
        return list_current(**kwargs)

    monkeypatch.setattr(feature, "list_current_features", unreadable)

    assert prune_rasters(city["root"], current_raster_keys(city["pb"])) == 0
    assert link.exists()


def test_a_file_a_map_record_names_is_not_pruned(
    city: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No row names the old population any more, and a failed lookup kept the records:
    the maps drawn from them still need its file."""
    from ghsci.api.maintenance_service import reclaim_project_space
    from tests._support.workflow_plane import make_control_plane

    pb, root, plane = city["pb"], city["root"], make_control_plane(tmp_path)
    publish_rasters(pb, root)
    key = attribute_raster_key(pb, "population_total", "peak")
    file = _files(city, key).value
    pb.grid_layers.retire(["population_total"])

    def reclaim() -> None:
        reclaim_project_space(city["backend"], plane, city["project_id"], dry_run=False)

    with monkeypatch.context() as patch:
        patch.setattr(pb.indicator_catalog, "get", lambda slug: 1 / 0)
        patch.setattr(city["backend"], "open_project_backend", lambda pid: pb)
        reclaim()
    assert _path(city, key).exists() and file.exists()

    reclaim()
    assert not _path(city, key).exists() and not file.exists()


def test_a_file_another_prune_removed_frees_nothing(city: dict[str, Any]) -> None:
    published = publish_rasters(city["pb"], city["root"])
    stale, leftover = _stray_files(city)
    gone = stale.stat().st_size
    real_glob = Path.glob

    def racing(self: Path, pattern: str) -> Any:
        found = list(real_glob(self, pattern))
        for path in found:
            if path == stale:
                path.unlink()  # another prune got there first
        return iter(found)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "glob", racing)
        assert prune_rasters(city["root"], published) == 1010 - gone
    assert not leftover.exists()


def test_without_the_population_only_the_rasters_that_need_it_are_gone(
    city: dict[str, Any],
) -> None:
    """Population is in its own raster and in the weighted ones: without its layer they
    have no key, so no URL; the others are published."""
    pb, root = city["pb"], city["root"]
    rest = {raster_key(pb, city["sets"][name]) for name in ("t_count", "t_mean")}
    ring_only = raster_key(pb, city["sets"]["t_ring_only"])
    [layer] = pb.grid_layers.files()
    layer.unlink()

    assert attribute_raster_key(pb, "population_total", "peak") is None
    assert raster_key(pb, city["sets"]["t_weighted"]) is None
    assert publish_rasters(pb, root) == RasterKeys(rest, complete=True)
    assert current_raster_keys(pb) == RasterKeys(rest | {ring_only}, complete=True)


def test_a_grid_with_no_lattice_prunes_nothing(
    city: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No lattice means no key can be computed, not that no raster is current."""
    pb, root = city["pb"], city["root"]
    publish_rasters(pb, root)
    before = set(rasters_dir(root).iterdir())
    monkeypatch.setattr(pb.grid_layers, "grid", lambda: None)

    # A read is asked on every page load: it says nothing.
    assert raster_key(pb, city["sets"]["t_mean"]) is None
    assert attribute_raster_key(pb, "population_total", "peak") is None
    assert "no grid lattice recorded" not in caplog.text

    for keys in (lambda: publish_rasters(pb, root), lambda: current_raster_keys(pb)):
        caplog.clear()
        keep = keys()
        assert caplog.text.count("no grid lattice recorded") == 1
        assert prune_rasters(root, keep) == 0
    assert set(rasters_dir(root).iterdir()) == before != set()


def test_a_scene_found_under_the_same_generation_joins_the_cached_manifest(
    city: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repeated data preparation on the same inputs that is stopped keeps the
    published generation, with the composite its imagery loader found this time;
    the next indicator run links it. The manifest cached before it lists it then."""
    from ghsci.api import workspace

    builds: list[None] = []
    build = workspace.build_layers_manifest

    def counted(*args: Any, **kwargs: Any) -> Any:
        builds.append(None)
        return build(*args, **kwargs)

    monkeypatch.setattr(workspace, "build_layers_manifest", counted)
    read = _workspace(city, tmp_path)

    def layers(**kwargs: Any) -> dict[str, str | None]:
        items = read(**kwargs).prepared_layers.items
        return {item.id: item.raster_url for item in items}

    publish_rasters(city["pb"], city["root"])
    before = layers()
    assert "population" in before and "ndvi_year" not in before
    assert len(builds) == 1

    _seed_composite(city)
    publish_rasters(city["pb"], city["root"])
    # the project DB is held: the cached map stands, never an empty one
    assert layers(readable=False) == before
    composite = composite_raster_key(_LAYER_KEY, 2)
    url = f"/api/v1/projects/{city['project_id']}/rasters/{composite}.json"
    assert layers()["ndvi_year"] == url
    assert len(builds) == 2

    # a superseded composite no prune took is not a new scene at every read
    _path(city, composite_raster_key("e" * 64, 1)).write_bytes(b"old")
    layers()
    layers()
    assert len(builds) == 3


def test_a_heat_layer_stored_under_the_same_generation_joins_the_cached_manifest(
    city: dict[str, Any], tmp_path: Path
) -> None:
    """As the scene above, for a grid layer: no file says which layer it is, so the
    project DB is asked, when it can be read."""
    pb = city["pb"]
    read = _workspace(city, tmp_path)

    def layers(**kwargs: Any) -> dict[str, str | None]:
        items = read(**kwargs).prepared_layers.items
        return {item.id: item.raster_url for item in items}

    publish_rasters(pb, city["root"])
    before = layers()
    assert set(before) == {"region", "population"}

    cells = pb.feature.list_current_feature_ids(feature_type_slug="grid_cell")
    write_layer(pb, "pop_density", dict.fromkeys(cells, 1.0))
    publish_rasters(pb, city["root"])

    assert layers(readable=False) == before
    key = attribute_raster_key(pb, "pop_density", "mean")
    url = f"/api/v1/projects/{city['project_id']}/rasters/{key}.json"
    assert layers() == before | {"heat_pop_density": url}
