"""What reads a result on the grid reads its layer (ADR 0028)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
import shapely

from ghsci.indicators import indicator_registry
from ghsci.orchestration.rasters import (
    current_raster_keys,
    publish_rasters,
)
from ghsci.spatial.snapshots import (
    materialize_generation_snapshots,
    result_name,
    snapshots_root,
)
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from tests._support.backends import open_backend, open_project
from tests._support.grid import grid_source, write_grid
from tests._support.indicator_results import (
    complete_on_grid,
    open_set,
    publish,
    raster_key,
)

pytestmark = pytest.mark.contract

MODE = "walking"
SLUG = "grid_area_sqkm"
CELLS = {"a": (0, 0), "b": (0, 1), "c": (1, 0)}


class Grid:
    def __init__(self, home: Any) -> None:
        self.backend = open_project(home).backend
        self.backend.indicator_catalog.sync(indicator_registry.to_manifest())
        self.a, self.b, self.c = write_grid(self.backend, CELLS).values()
        self.directory = home.project_lifecycle.grid_dir(self.backend.project_id)

    def result(
        self,
        values: dict[FeatureId, float | None],
        slug: str = SLUG,
        scenario_id: Any = None,
    ) -> Any:
        opened = open_set(
            self.backend, slug, network_mode=MODE, scenario_id=scenario_id
        )
        return complete_on_grid(self.backend, opened.id, values)

    def file(self, result: Any) -> Path:
        path: Path = self.directory / f"{result.grid_layer_digest}.tif"
        return path


def _region(backend: Any) -> FeatureId:
    region = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    [row] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region.id,
                type_slug="region",
                source_id=grid_source(backend).id,
                ingestion_run_id=backend.contract_ingestion_run_id,
                geometry_wkb_hex=shapely.to_wkb(shapely.box(0, 0, 1, 1), hex=True),
                source_record_ref="region",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    fid: FeatureId = row.id
    return fid


@pytest.fixture
def grid(backend_kind: str, tmp_path: Path) -> Iterator[Grid]:
    with open_backend(backend_kind, tmp_path) as home:
        yield Grid(home)


def test_a_comparison_reads_two_layers(grid: Grid) -> None:
    """A square in both results is compared, its nulls too; one in a single result is
    not, as with rows."""
    a, b, c = grid.a, grid.b, grid.c
    publish(grid.backend, grid.result({a: 1.0, b: None, c: 3.0}))
    sid = grid.backend.scenario.create_scenario(
        project_id=grid.backend.project_id,
        name="s",
        config_snapshot_id=grid.backend.contract_snapshot_id,
    )

    def compare(**page: Any) -> list[tuple[Any, ...]]:
        return [
            (
                r.feature_id,
                r.baseline_value_numeric,
                r.scenario_value_numeric,
                r.delta_numeric,
            )
            for r in grid.backend.serving.list_indicator_compare(
                indicator_slug=SLUG, scenario_id=sid, network_mode=MODE, **page
            )
        ]

    assert compare() == []  # no scenario result yet
    publish(grid.backend, grid.result({a: 2.5, b: 5.0}, scenario_id=sid))
    rows = sorted([(a, 1.0, 2.5, 1.5), (b, None, 5.0, None)])
    assert compare() == rows
    assert compare(limit=1) == rows[:1]
    assert compare(cursor=str(rows[0][0])) == rows[1:]


def test_the_results_file_holds_the_layers(grid: Grid, tmp_path: Path) -> None:
    backend, root = grid.backend, tmp_path / "artifacts"
    region = open_set(backend, "region_population", network_mode=MODE)
    backend.indicator_result.write_results_and_complete(
        region.id,
        [
            IndicatorResultRow(
                result_set_id=region.id,
                feature_id=_region(backend),
                value_type="numeric",
                value_numeric=7.0,
                computed_at=datetime.now(UTC),
            )
        ],
        completed_at=datetime.now(UTC),
    )
    one = grid.result({grid.b: None, grid.a: 0.1 + 0.2})
    two = grid.result({grid.c: 4.0}, slug="grid_intersection_count")
    publish(backend, region, one, two)

    def snapshot() -> tuple[Any, dict[str, Any]]:
        materialize_generation_snapshots(
            project_backend=backend,
            artifact_root=root,
            data_generation="g",
            phase="results",
        )
        folder = snapshots_root(root) / "g"
        manifest = json.loads((folder / "manifest.json").read_text())
        name = "indicator_results.parquet"
        return pq.ParquetFile(folder / name), manifest["files"][name]

    def rows(result: Any, values: dict[FeatureId, float | None]) -> list[Any]:
        return [
            {
                "feature_id": str(fid),
                "indicator_slug": result.indicator_slug,
                "network_mode": MODE,
                "result_set_id": str(result.id),
                "value_numeric": values[fid],
                "quality_flag": "null" if values[fid] is None else "ok",
            }
            for fid in sorted(values)
        ]

    whole, entry = snapshot()
    assert whole.schema_arrow.names == [
        "feature_id",
        "indicator_slug",
        "network_mode",
        "result_set_id",
        "value_numeric",
        "quality_flag",
    ]
    assert [str(t) for t in whole.schema_arrow.types] == [
        *["string"] * 4,
        "double",
        "string",
    ]
    groups = [whole.read_row_group(i).to_pylist() for i in range(whole.num_row_groups)]
    assert [len(g) for g in groups] == [1, 2, 1]  # the rows, then a group per layer
    assert groups[0][0]["quality_flag"] == "ok"
    assert groups[1:] == [
        rows(one, {grid.a: 0.1 + 0.2, grid.b: None}),
        rows(two, {grid.c: 4.0}),
    ]
    assert entry["identity"] and "missing_layers" not in entry

    # One that cannot be read is left out and named, and the file is not taken for the
    # whole one once the layer is back.
    content = grid.file(one).read_bytes()
    grid.file(one).write_bytes(b"damaged")
    damaged, entry = snapshot()
    assert damaged.read().num_rows == 4  # an unchanged file is not written again
    (snapshots_root(root) / "g" / "manifest.json").unlink()
    damaged, entry = snapshot()
    assert damaged.read().num_rows == 2
    assert (
        entry["missing_layers"] == [result_name(SLUG, MODE)] and "identity" not in entry
    )
    grid.file(one).unlink()
    missing, entry = snapshot()
    assert missing.read().num_rows == 2 and entry["missing_layers"] == [
        result_name(SLUG, MODE)
    ]
    grid.file(one).write_bytes(content)
    back, entry = snapshot()
    assert back.read().num_rows == 4 and "missing_layers" not in entry


def test_the_map_has_no_key_for_a_lost_result(grid: Grid) -> None:
    result = grid.result({grid.a: 1.0})
    publish(grid.backend, result)
    root = grid.directory.parent
    key = raster_key(grid.backend, result.id)
    assert key is not None and key in publish_rasters(grid.backend, root).keys

    grid.file(result).unlink()

    assert key not in current_raster_keys(grid.backend).keys
    assert key not in publish_rasters(grid.backend, root).keys
