"""The population of the grid is a layer (ADR 0028): the grid's loader stores it with
the squares, and what reads or weighs by it follows it."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pyproj
import pytest
import rasterio

from ghsci.api.layers_service import _choropleth_stats
from ghsci.indicators import indicator_registry
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators._weights import ANALYSIS_REGION_OVERLAP_ATTRIBUTE
from ghsci.indicators.worker import IndicatorWorker
from ghsci.loaders import LoaderRunner
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.result import LoaderRunResult
from ghsci.orchestration.rasters import (
    current_raster_keys,
    grid_raster_key,
    publish_rasters,
    rasters_dir,
)
from ghsci.spatial.layer_registry import LAYER_REGISTRY
from ghsci.spatial.snapshots import materialize_generation_snapshots, snapshots_root
from ghsci.storage.ids import RunId, ScenarioDeltaId
from ghsci.storage.interfaces.scenario import ScenarioDelta
from tests._support.backends import open_backend, open_project
from tests._support.grid import write_layer
from tests._support.real_chain import seed_real_chain_backend

pytestmark = pytest.mark.contract

PEOPLE = "population_total"
BBOX = (0.1, 0.1, 0.3, 0.3)
# In the middle of the region, on a pixel of ``_raster``.
HOLE = (16, 4)

METRIC = {"grid_method": "metric_regular", "grid_size_m": 2000.0}
PIXELS = {"grid_method": "raster_pixels"}
RESAMPLED = {"grid_method": "raster_pixels", "resample_m": 2000.0}


def _raster(path: Path, *, scale: float = 1.0, hole: bool = False) -> Path:
    """20 x 20 pixels of 0.05 degrees over (0, 0, 1, 1), each with its own people."""
    people = scale * np.arange(1.0, 401.0, dtype="float32").reshape(20, 20)
    if hole:
        people[HOLE] = np.nan
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=20,
        height=20,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=rasterio.transform.from_origin(0.0, 1.0, 0.05, 0.05),
    ) as dst:
        dst.write(people, 1)
    return path


class City:
    """The region and the grid, loaded as a run does."""

    def __init__(self, home: Any, tmp_path: Path) -> None:
        self.project = open_project(home)
        self.backend = self.project.backend
        self.seeded = seed_real_chain_backend(self.backend)
        self.tmp_path = tmp_path

    def run(
        self, raster: Path, *, bbox: tuple[float, ...] = BBOX, **grid: Any
    ) -> LoaderRunResult:
        """The result of the grid's step."""
        return LoaderRunner(
            project_backend=self.backend,
            project_id=self.project.project_id,
            config_snapshot_id=self.backend.contract_snapshot_id,
            phase_run_id=RunId(uuid4()),
            scratch_dir=self.tmp_path / "scratch",
        ).run(
            [RegionLoader, RasterGridLoader],
            sources={
                "region": self.seeded["region_src"],
                "raster_grid": self.seeded["raster_grid_src"],
            },
            params_by_role={
                "region": {
                    "bounds": {"bbox": bbox},
                    "feature_type_id": str(self.seeded["region_ftype"]),
                    "buffer_m": 0.0,
                },
                "raster_grid": {
                    "feature_type_id": str(self.seeded["grid_ftype"]),
                    "source_path": str(raster),
                    "attribute_key": PEOPLE,
                    "unit": "people",
                    "validate_as_cog": False,
                    "value_semantics": "count",
                    "nodata_policy": "missing",
                    **grid,
                },
            },
        )["raster_grid"]

    def squares(self) -> list[Any]:
        return list(
            self.backend.feature.list_current_features(feature_type_slug="grid_cell")
        )

    def people(self) -> dict[Any, float | None]:
        values: dict[Any, float | None] = self.backend.grid_layers.values(
            PEOPLE, include_nulls=True
        )
        return values

    def average(
        self, slug: str = "urban_heat_land_surface_temp_c", scenario_id: Any = None
    ) -> float:
        """The people's average of ``slug`` over the region, by the real worker."""
        worker = IndicatorWorker(
            project_backend=self.backend,
            project_id=self.project.project_id,
            config_snapshot_id=self.backend.contract_snapshot_id,
            registry=indicator_registry,
            scratch_dir=self.tmp_path / "work",
        )
        worker.run_indicator(slug, scenario_id=scenario_id)
        done = worker.run_indicator(f"pop_{slug}", scenario_id=scenario_id)
        [row] = self.backend.indicator_result.list_results(done.id)
        return float(row.value_numeric)


@pytest.fixture
def city(backend_kind: str, tmp_path: Path) -> Iterator[City]:
    with open_backend(backend_kind, tmp_path / "db") as home:
        yield City(home, tmp_path)


def _pixel_people(square: Any) -> float | None:
    """What ``_raster`` holds at a square that is one of its pixels."""
    row, col = square.attributes_json["row"], square.attributes_json["col"]
    return None if (row, col) == HOLE else float(row * 20 + col + 1)


@pytest.mark.parametrize("grid", [PIXELS, METRIC, RESAMPLED], ids=str)
def test_the_people_of_each_square_read_back(
    city: City, tmp_path: Path, grid: dict[str, Any]
) -> None:
    result = city.run(_raster(tmp_path / "pop.tif", hole=True), **grid)

    people = city.people()
    squares = city.squares()
    assert people.keys() == {s.id for s in squares}
    assert None in people.values() and any(people.values())
    # What the step built, square for square, under the ids it was stored with.
    [layer] = result.batch.grid_layers
    built = dict(
        zip(result.batch.features.source_record_ref, layer.values, strict=True)
    )
    assert {s.source_record_ref: people[s.id] for s in squares} == {
        ref: None if math.isnan(v) else v for ref, v in built.items()
    }
    if grid is PIXELS:
        assert people == {s.id: _pixel_people(s) for s in squares}

    # Once: no row of the grid, and no copy in a square.
    assert not city.backend.observation.list_current_observations(
        feature_type_slug="grid_cell"
    )
    assert not any(PEOPLE in s.attributes_json for s in squares)
    row = city.backend.grid_layers.input(PEOPLE)
    assert row.unit == "people"
    note = row.lineage_json
    assert note["band"] == 1
    assert note["nodata_policy"] == "missing"
    assert note["grid_method"] == grid["grid_method"]
    assert not {"row", "col"} & set(note)


_GHS_POP = (
    Path(__file__).resolve().parents[2]
    / "src/ghsci/loaders/data/las_palmas_ghs_pop_e2020_r2022a.tif"
)


def test_a_canonical_grid_stores_its_people(city: City) -> None:
    with rasterio.open(_GHS_POP) as src:
        left, top = src.bounds.left + 940_000.0, src.bounds.top - 752_000.0
        bbox = pyproj.Transformer.from_crs(
            src.crs, "EPSG:4326", always_xy=True
        ).transform_bounds(left, top - 2000.0, left + 2000.0, top)
    result = city.run(
        _GHS_POP,
        bbox=bbox,
        grid_method="canonical",
        active_grid_name="g1_mollweide_100m",
        dataset_id="ghs_pop_2023a",
        nodata_policy="zero",
    )

    [layer] = result.batch.grid_layers
    people = city.people()
    assert sum(people.values()) == pytest.approx(layer.values.sum())
    assert sum(people.values()) > 0
    note = city.backend.grid_layers.input(PEOPLE).lineage_json
    assert note["grid_method"] == "canonical" and note["allocation_id"]


@pytest.mark.parametrize("grid", [PIXELS, METRIC], ids=str)
def test_a_filtered_grid_holds_only_the_kept_squares(
    city: City, tmp_path: Path, grid: dict[str, Any]
) -> None:
    raster = _raster(tmp_path / "pop.tif", hole=True)
    city.run(raster, **grid)
    refs = {s.id: s.source_record_ref for s in city.squares()}
    every = {refs[fid]: people for fid, people in city.people().items()}
    least = sorted(v for v in every.values() if v is not None)[len(every) // 2]

    city.run(
        raster,
        **grid,
        threshold={"enabled": True, "value": least, "on_missing": "drop"},
    )

    refs = {s.id: s.source_record_ref for s in city.squares()}
    kept = {refs[fid]: people for fid, people in city.people().items()}
    assert kept == {r: v for r, v in every.items() if v is not None and v >= least}
    assert 0 < len(kept) < len(every)


def test_new_population_on_the_same_grid_moves_what_it_weights(
    city: City, tmp_path: Path
) -> None:
    city.run(_raster(tmp_path / "a.tif"), **PIXELS)
    squares = {s.id for s in city.squares()}
    heat = {fid: 20.0 + i for i, fid in enumerate(sorted(squares))}
    write_layer(city.backend, "lst_c", heat)
    people, digest = city.people(), city.backend.grid_layers.digest(PEOPLE)
    before = city.average()

    # Twice the people on the first half of the squares.
    other = _raster(tmp_path / "b.tif")
    with rasterio.open(other, "r+") as dst:
        band = dst.read(1)
        band[:, :5] *= 2
        dst.write(band, 1)
    city.run(other, **PIXELS)

    assert {s.id for s in city.squares()} == squares
    assert city.backend.grid_layers.values("lst_c") == heat
    assert city.people() != people
    assert city.backend.grid_layers.digest(PEOPLE) not in (None, digest)
    assert city.average() != before


def test_a_reused_grid_gives_its_population(city: City, tmp_path: Path) -> None:
    raster = _raster(tmp_path / "pop.tif", hole=True)
    ran = city.run(raster, **METRIC)
    reused = city.run(raster, **METRIC)
    assert reused.ingestion_run_id == ran.ingestion_run_id
    assert not reused.batch.grid_layers, "the second is the stored output, not a batch"

    stored = city.people()
    for result in (ran, reused):
        assert result.applied["grid_layers"] == {PEOPLE: stored}
        people = _upstreams.population_by_cell(result)
        assert people == {k: v for k, v in stored.items() if v is not None}
        assert people.keys() < set(_upstreams.grid_cell_ids(result))
        # A consumer looks a square up by the id it was given.
        assert people.keys() < {cell.id for cell in _upstreams.grid_cells(result)}


def test_a_scenario_weighs_by_its_own_people(city: City, tmp_path: Path) -> None:
    city.run(_raster(tmp_path / "pop.tif"), **PIXELS)
    backend = city.backend
    people = city.people()
    heat = {fid: 20.0 + i for i, fid in enumerate(sorted(people))}
    write_layer(backend, "lst_c", heat)
    baseline = city.average()
    same, sid = (
        backend.scenario.create_scenario(
            project_id=city.project.project_id,
            name=name,
            config_snapshot_id=backend.contract_snapshot_id,
        )
        for name in ("nothing changes", "nobody in the hottest square")
    )
    assert city.average(scenario_id=same) == baseline

    hottest = max(heat, key=heat.__getitem__)
    backend.scenario.add_delta(
        sid,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=sid,
            delta_kind="observation_override",
            target_feature_id=hottest,
            target_attribute_key=PEOPLE,
            payload_json={"value_type": "numeric", "value_numeric": 0.0},
            created_at=datetime.now(UTC),
        ),
    )
    moved = city.average(scenario_id=sid)
    # Its people are in what the result is recorded as made from.
    resolved = InputResolver(backend, indicator_registry).resolve(
        indicator_registry.get_spec("pop_urban_heat_land_surface_temp_c"),
        scenario_id=sid,
    )
    assert resolved["cell_value"].weights == {**people, hottest: 0.0}
    inside = backend.feature.list_current_feature_attribute(
        feature_type_slug="grid_cell", attribute_key=ANALYSIS_REGION_OVERLAP_ATTRIBUTE
    )
    weights = {f: people[f] * inside[f] for f in heat if f != hottest}
    assert moved == pytest.approx(
        sum(heat[f] * w for f, w in weights.items()) / sum(weights.values()), rel=1e-12
    )
    assert moved < baseline == city.average()


def test_files_and_maps_show_the_people_or_say_they_are_missing(
    city: City, tmp_path: Path
) -> None:
    """The population raster, the map's statistics and the snapshot's grid read the
    layer; without it each does without, and none shows it as zero."""
    city.run(_raster(tmp_path / "pop.tif", hole=True), **PIXELS)
    backend, root = city.backend, tmp_path / "artifacts"
    people = city.people()
    some = [v for v in people.values() if v is not None]
    style = LAYER_REGISTRY["grid_cell"]

    def snapshot(generation: str) -> tuple[Any, dict[str, Any]]:
        materialize_generation_snapshots(
            project_backend=backend,
            artifact_root=root,
            data_generation=generation,
            phase="geometry",
        )
        folder = snapshots_root(root) / generation
        manifest = json.loads((folder / "manifest.json").read_text())
        return pq.read_table(folder / "grid_cell.parquet"), manifest["files"][
            "grid_cell.parquet"
        ]

    key = grid_raster_key(backend, None, attribute=PEOPLE)
    assert key in publish_rasters(backend, root).keys
    with rasterio.open(rasters_dir(root) / f"{key}.tif") as src:
        assert np.nansum(src.read(1)) == pytest.approx(sum(some))
    stats = _choropleth_stats(backend, style)
    assert stats is not None and (stats.min, stats.max) == (min(some), max(some))
    table, entry = snapshot("with")
    assert table.column_names == ["id", "name", PEOPLE, "geometry"]
    assert table.schema.field(PEOPLE).type == pa.float64()
    assert dict(
        zip(table["id"].to_pylist(), table[PEOPLE].to_pylist(), strict=True)
    ) == {str(fid): value for fid, value in people.items()}
    assert "missing_layers" not in entry

    [file] = backend.grid_layers.files()
    content = file.read_bytes()
    file.unlink()
    assert grid_raster_key(backend, None, attribute=PEOPLE) is None
    assert key not in current_raster_keys(backend).keys
    assert _choropleth_stats(backend, style) is None
    table, entry = snapshot("without")
    assert table.column_names == ["id", "name", "geometry"]
    assert entry["missing_layers"] == [PEOPLE]

    # A damaged file still has its digest. Once it is whole again, the snapshot written
    # without the column is not taken for the whole one. (A new folder: the snapshot
    # "with" would be reused.)
    root = tmp_path / "damaged"
    file.write_bytes(b"damaged")
    assert snapshot("damaged")[1]["missing_layers"] == [PEOPLE]
    file.write_bytes(content)
    table, entry = snapshot("damaged")
    assert PEOPLE in table.column_names and "missing_layers" not in entry
