"""Tier 3 — the custom-area grain against a real project database (ADR 0020).

A synthetic city through the real resolver and worker: the areas' figures, the
rowless sample-point results they read, and scenarios. Areas carry no relationship
rows, and that is load-bearing: containment is one parent per child, and the
region's scenario rollups read every containment edge, whatever its child type.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import shapely
from rasterio.transform import from_origin
from shapely.geometry import box

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.methodology import DEFAULT_METHODOLOGY
from ghsci.indicators.planner import catalog_execution_order
from ghsci.loaders.builtins.custom_areas import CustomAreasLoader
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.storage.ids import ConfigSnapshotId, FeatureId, ProjectId, ScenarioDeltaId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.scenario import ScenarioDelta
from ghsci.testing import make_project_config
from ghsci.testing.synthetic import seed_synthetic_city
from tests._support.backends import ingestion_run, open_backend, open_project

_NOW = datetime.now(UTC)


@pytest.fixture
def city(backend_kind: str, tmp_path: Path) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as handle:
        backend = open_project(handle, project_id).backend
        backend.indicator_catalog.sync(indicator_registry.to_manifest())
        seed_synthetic_city(
            backend, scale="small", config_snapshot_id=ConfigSnapshotId(uuid4())
        )
        yield backend, project_id


def _region(backend: Any) -> Any:
    [region] = backend.feature.list_current_features(feature_type_slug="region")
    return region


def _bounds(backend: Any) -> tuple[float, float, float, float]:
    geometry = shapely.from_wkb(_region(backend).geometry_wkb_hex)
    return tuple(geometry.bounds)


def _hex(geometry: Any) -> str:
    return shapely.to_wkb(geometry, hex=True).upper()


def _provisioned(backend: Any) -> tuple[Any, Any]:
    """The feature type and source a run provisions before the loader."""
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="custom_area", name="Custom Area", geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="custom_areas",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="custom_areas",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "areas",
            "attribution": "x",
            "license": "Unknown",
            "citations": [],
        },
    )
    return ftype, source


def _seed_areas(backend: Any, shapes: list[Any]) -> list[Any]:
    ftype, source = _provisioned(backend)
    run = ingestion_run(backend)
    cells = backend.feature.list_current_features(feature_type_slug="grid_cell")
    footprints = {
        str(cell.id): shapely.from_wkb(cell.geometry_wkb_hex) for cell in cells
    }

    def shares(shape: Any) -> dict[str, float]:
        """What the loader stores: the part of each cell inside the area."""
        found = {
            key: shape.intersection(cell).area / cell.area
            for key, cell in footprints.items()
        }
        return {key: min(1.0, share) for key, share in found.items() if share > 0}

    return backend.feature.bulk_insert_features(  # type: ignore[no-any-return]
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="custom_area",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_hex(shape),
                name=f"Area {index}",
                source_record_ref=f"area:{index}",
                attributes_json={
                    "cell_people_shares": shares(shape),
                    "cell_area_shares": shares(shape),
                },
                valid_from=_NOW,
            )
            for index, shape in enumerate(shapes)
        ]
    )


def _halves(backend: Any) -> list[Any]:
    x0, y0, x1, y1 = _bounds(backend)
    middle = (x0 + x1) / 2
    return [box(x0, y0, middle, y1), box(middle, y0, x1, y1)]


def _worker(backend: Any, project_id: ProjectId, tmp_path: Path) -> IndicatorWorker:
    return IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        registry=indicator_registry,
        scratch_dir=tmp_path,
    )


def _closure(*slugs: str) -> list[str]:
    """``slugs`` and everything they read, in run order."""
    needed: set[str] = set()
    pending = list(slugs)
    while pending:
        slug = pending.pop()
        if slug in needed:
            continue
        needed.add(slug)
        pending += [
            inp.dependency_indicator_slug
            for inp in indicator_registry.get_spec(slug).inputs.values()
            if isinstance(inp, IndicatorResultInput)
        ]
    return [slug for slug in catalog_execution_order() if slug in needed]


def _run(
    worker: IndicatorWorker,
    *slugs: str,
    scenario_id: Any = None,
    methodology: str = DEFAULT_METHODOLOGY,
) -> dict[str, Any]:
    return {
        slug: worker.run_indicator(
            slug, scenario_id=scenario_id, methodology=methodology
        )
        for slug in _closure(*slugs)
    }


def _values(backend: Any, result_set: Any) -> dict[Any, float | None]:
    return dict(backend.indicator_result.list_values_for_set(result_set.id))


@pytest.mark.contract
def test_tiled_areas_give_each_person_to_one_area(
    city: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = city
    west, east = _seed_areas(backend, _halves(backend))

    sets = _run(_worker(backend, project_id, tmp_path), "area_population")
    people = _values(backend, sets["area_population"])
    everyone = backend.grid_layers.values("population_total")

    assert set(people) == {west.id, east.id}
    assert sum(v for v in people.values() if v) == pytest.approx(sum(everyone.values()))


@pytest.mark.contract
def test_the_weighted_figures_average_back_to_the_citys(
    city: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = city
    _seed_areas(backend, _halves(backend))

    sets = _run(
        _worker(backend, project_id, tmp_path),
        "area_population",
        "area_pop_pct_access_500m_convenience_score",
        "pop_pct_access_500m_convenience_score",
    )
    people = _values(backend, sets["area_population"])
    means = _values(backend, sets["area_pop_pct_access_500m_convenience_score"])
    [city_mean] = _values(
        backend, sets["pop_pct_access_500m_convenience_score"]
    ).values()

    assert len(means) == 2
    total = sum(people[area] for area in means)
    assert sum(means[area] * people[area] for area in means) / total == pytest.approx(
        city_mean
    )


@pytest.mark.contract
def test_an_area_figure_is_written_under_the_area(
    city: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = city
    [area] = _seed_areas(backend, [box(*_bounds(backend))])
    sets = _run(
        _worker(backend, project_id, tmp_path), "area_sqkm", "area_grid_cell_count"
    )

    assert set(_values(backend, sets["area_sqkm"])) == {area.id}
    assert _values(backend, sets["area_grid_cell_count"])[area.id] == len(
        backend.feature.list_current_feature_ids(feature_type_slug="grid_cell")
    )


@pytest.mark.contract
def test_means_of_rowless_sample_results_reach_the_area(
    city: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = city
    [area] = _seed_areas(backend, [box(*_bounds(backend))])
    sets = _run(
        _worker(backend, project_id, tmp_path),
        "area_pct_access_500m_convenience_score",
    )
    assert (
        backend.indicator_result.list_results(sets["sp_access_convenience_score"].id)
        == []
    ), "the sample-point base keeps no rows, which is the point of this test"
    means = _values(backend, sets["area_pct_access_500m_convenience_score"])
    assert 0 < means[area.id] <= 100


@pytest.mark.contract
def test_a_file_added_after_a_run_rebuilds_the_rowless_values_it_needs(
    city: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = city
    _run(_worker(backend, project_id, tmp_path), "sp_access_convenience_score")

    [area] = _seed_areas(backend, [box(*_bounds(backend))])
    # A new run: the producer's set is reused rowless, and only this consumer wants it.
    sets = _run(
        _worker(backend, project_id, tmp_path),
        "area_pct_access_500m_convenience_score",
    )
    means = _values(backend, sets["area_pct_access_500m_convenience_score"])
    assert 0 < means[area.id] <= 100


@pytest.mark.contract
def test_a_scenario_cell_is_counted_without_any_stored_edge_to_maintain(
    city: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = city
    [area] = _seed_areas(backend, [box(*_bounds(backend))])
    worker = _worker(backend, project_id, tmp_path)
    # A scenario cell has no stored share, so the planar rule ("whole") counts it.
    legacy = "legacy_v4_16"
    baseline = _values(
        backend,
        _run(worker, "area_grid_cell_count", methodology=legacy)[
            "area_grid_cell_count"
        ],
    )

    x0, y0, _, _ = _bounds(backend)
    [cell, *_] = backend.feature.list_current_features(feature_type_slug="grid_cell")
    scenario_id = backend.scenario.create_scenario(
        project_id=project_id, name="s", config_snapshot_id=ConfigSnapshotId(uuid4())
    )
    backend.scenario.add_delta(
        scenario_id,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=scenario_id,
            delta_kind="feature_add",
            target_feature_type_slug="grid_cell",
            target_feature_id=FeatureId(uuid4()),
            payload_json={
                "feature_type_id": str(cell.feature_type_id),
                "source_id": str(cell.source_id),
                "ingestion_run_id": str(cell.ingestion_run_id),
                "geometry_wkb_hex": _hex(box(x0, y0, x0 + 0.001, y0 + 0.001)),
                "source_record_ref": "scenario_cell",
            },
            created_at=_NOW,
        ),
    )
    overlaid = worker.run_indicator(
        "area_grid_cell_count", scenario_id=scenario_id, methodology=legacy
    )
    assert _values(backend, overlaid)[area.id] == baseline[area.id] + 1


@pytest.mark.contract
def test_one_area_over_the_whole_city_has_the_citys_mean_to_the_bit(
    city: tuple[Any, ProjectId], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The city and its areas are averaged by one function, over the same squares and
    the same shares of them, one below 1."""
    backend, project_id = city
    square = shapely.from_wkb(
        backend.feature.list_current_features(feature_type_slug="grid_cell")[
            0
        ].geometry_wkb_hex
    )
    x0, y0, x1, y1 = square.bounds
    half = box(x0, y0, (x0 + x1) / 2, y1)
    [area] = _seed_areas(backend, [box(*_bounds(backend)).difference(half)])
    shares = area.attributes_json["cell_people_shares"]
    assert min(shares.values()) == pytest.approx(0.5)
    # The synthetic city's squares are all whole: give it the area's shares.
    monkeypatch.setattr(
        backend.feature,
        "list_current_feature_attribute",
        lambda **_kw: {FeatureId(UUID(key)): share for key, share in shares.items()},
    )
    slugs = (
        "pop_pct_access_500m_convenience_score",
        "area_pop_pct_access_500m_convenience_score",
    )
    sets = _run(_worker(backend, project_id, tmp_path), *slugs)
    [of_city], [of_area] = (_values(backend, sets[slug]).values() for slug in slugs)
    assert of_city == of_area


@pytest.mark.contract
@pytest.mark.parametrize(
    "slug",
    [
        "area_population",
        "pop_pct_access_500m_convenience_score",
        "area_pop_pct_access_500m_convenience_score",
    ],
)
def test_an_empty_scenario_gives_the_baseline_to_the_bit(
    city: tuple[Any, ProjectId], tmp_path: Path, slug: str
) -> None:
    backend, project_id = city
    _seed_areas(backend, _halves(backend))
    worker = _worker(backend, project_id, tmp_path)
    baseline = _values(backend, _run(worker, slug)[slug])

    scenario_id = backend.scenario.create_scenario(
        project_id=project_id, name="s", config_snapshot_id=ConfigSnapshotId(uuid4())
    )
    overlaid = _values(backend, _run(worker, slug, scenario_id=scenario_id)[slug])
    assert overlaid == baseline


@pytest.mark.contract
def test_the_regions_scenario_rollups_are_undisturbed_by_areas(
    city: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """They read every containment edge whatever its child: an edge from an area
    would arrive as a cell without people, and raise."""
    backend, project_id = city
    _seed_areas(backend, _halves(backend))
    scenario_id = backend.scenario.create_scenario(
        project_id=project_id, name="s", config_snapshot_id=ConfigSnapshotId(uuid4())
    )
    spec = indicator_registry.get_spec("region_population")
    resolved = InputResolver(backend, indicator_registry).resolve(
        spec, scenario_id=scenario_id
    )
    children = {
        child for cells in resolved["cell_overlap"].data.values() for child in cells
    }
    cells = backend.feature.list_current_feature_ids(feature_type_slug="grid_cell")
    assert children == set(cells)


def _derive(
    backend: Any,
    project_id: ProjectId,
    tmp_path: Path,
    path: Path,
    region: LoaderRunResult,
    population: dict[str, Any],
) -> CuratedWriteBatch:
    ftype, source = _provisioned(backend)
    ctx = LoaderContext(
        project_id=project_id,
        source_id=source.id,
        ingestion_run_id=ingestion_run(backend),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params={
            "source_path": str(path),
            "feature_type_id": str(ftype.id),
            "region_record_ref": _region(backend).source_record_ref,
            "population_border_cells": "share",
        },
        started_at=datetime.now(UTC),
    )
    return CustomAreasLoader().derive(
        ctx, {"region": region, "raster_grid": _grid_result(backend, population)}
    )


def _grid_result(backend: Any, population: dict[str, Any]) -> Any:
    """The ``raster_grid`` upstream: the city's cells, one person in each, and the
    grid's params as resolved in this apply (the raster it read)."""
    cells = backend.feature.list_current_features(feature_type_slug="grid_cell")
    return SimpleNamespace(
        applied={
            "features": cells,
            "grid_layers": {"population_total": {cell.id: 1.0 for cell in cells}},
        },
        params=population,
        source_content_sha256="sha256-of-population",
    )


def _population_raster(backend: Any, tmp_path: Path) -> dict[str, Any]:
    """The grid's params: a uniform raster over the city's bounds."""
    x0, y0, x1, y1 = _bounds(backend)
    size = max(x1 - x0, y1 - y0) / 50
    path = tmp_path / "population.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=int((y1 - y0) / size) + 2,
        width=int((x1 - x0) / size) + 2,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(x0 - size, y1 + size, size, size),
        nodata=-200.0,
    ) as dst:
        dst.write(np.ones((dst.height, dst.width), dtype="float32"), 1)
    return {
        "source_path": str(path),
        "feature_type_id": str(uuid4()),
        "attribute_key": "population_total",
        "unit": "people",
    }


def _region_result(backend: Any) -> LoaderRunResult:
    region = _region(backend)
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=region.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [region]},
    )


@pytest.mark.contract
def test_the_batch_lands_and_a_smaller_file_retires_what_it_dropped(
    city: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = city
    west, east = _halves(backend)
    path = tmp_path / "areas.geojson"

    def write(shapes: list[Any]) -> None:
        gpd.GeoDataFrame(geometry=shapes, crs="EPSG:4326").to_file(path)
        backend.apply_curated_write_batch(
            _derive(
                backend,
                project_id,
                tmp_path,
                path,
                _region_result(backend),
                _population_raster(backend, tmp_path),
            )
        )

    write([west, east])
    current = backend.feature.list_current_features(feature_type_slug="custom_area")
    assert sorted(row.source_record_ref for row in current) == ["area:0", "area:1"]

    write([west])
    current = backend.feature.list_current_features(feature_type_slug="custom_area")
    assert [row.source_record_ref for row in current] == ["area:0"]


@pytest.mark.contract
def test_removing_the_file_retires_the_areas_and_with_them_their_indicators(
    city: tuple[Any, ProjectId],
) -> None:
    backend, _ = city
    _seed_areas(backend, _halves(backend))
    areas = CustomAreasConfig(path="/uploads/areas.gpkg")
    config = make_project_config()

    provision_apply(config.model_copy(update={"custom_areas": areas}), backend)
    assert backend.feature.exists_current_feature_type("custom_area")

    provision_apply(config, backend)
    assert not backend.feature.exists_current_feature_type("custom_area")
