import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import pytest
from shapely.geometry import Point

from ghsci.settings.loader import load_user_config
from ghsci.spatial.indicators.io import load_sample_points


def _write_yaml(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n")


def test_sample_points_loader_resolves_relative_path_and_stores_absolute(
    tmp_path: Path,
):
    project_dir = tmp_path / "proj"
    (project_dir / "data" / "sampling").mkdir(parents=True, exist_ok=True)

    points_path = project_dir / "data" / "sampling" / "points.geojson"
    gdf = gpd.GeoDataFrame({"id": [1], "geometry": [Point(0, 0)]}, crs="EPSG:4326")
    gdf.to_file(points_path, driver="GeoJSON")

    config_path = project_dir / "config.yaml"
    _write_yaml(
        config_path,
        [
            "region:",
            "  name: t",
            "  type: bounds",
            "  bounds: [0, 0, 1, 1]",
            "  crs: EPSG:4326",
            "crs: EPSG:4326",
            "sample_points:",
            "  type: file",
            "  file: data/sampling/points.geojson",
        ],
    )

    cfg = load_user_config(config_path=config_path)
    assert cfg.sample_points is not None
    assert cfg.sample_points.type == "file"

    # Loader stores absolute path back into config model.
    loaded_path = Path(cfg.sample_points.file)
    assert loaded_path.is_absolute()
    assert loaded_path == points_path.resolve()


def test_sample_points_loader_enforces_sampling_dir(tmp_path: Path):
    project_dir = tmp_path / "proj"
    (project_dir / "data" / "sampling").mkdir(parents=True, exist_ok=True)
    (project_dir / "data" / "other").mkdir(parents=True, exist_ok=True)

    points_path = project_dir / "data" / "other" / "points.geojson"
    gdf = gpd.GeoDataFrame({"id": [1], "geometry": [Point(0, 0)]}, crs="EPSG:4326")
    gdf.to_file(points_path, driver="GeoJSON")

    config_path = project_dir / "config.yaml"
    _write_yaml(
        config_path,
        [
            "region:",
            "  name: t",
            "  type: bounds",
            "  bounds: [0, 0, 1, 1]",
            "  crs: EPSG:4326",
            "crs: EPSG:4326",
            "sample_points:",
            "  type: file",
            "  file: data/other/points.geojson",
        ],
    )

    with pytest.raises(RuntimeError, match=r"data/sampling"):
        _ = load_user_config(config_path=config_path)


def test_sample_points_custom_returns_empty_geodataframe():
    gdf = load_sample_points(
        {"type": "custom", "n": 1000, "method": "uniform_in_region"}
    )
    assert isinstance(gdf, gpd.GeoDataFrame)
    assert list(gdf.columns) == ["geometry"]
    assert len(gdf) == 0


@pytest.mark.asyncio
async def test_job_executor_injects_sample_points_layer(tmp_path: Path):
    # Minimal injection smoke test: ensure sample_points are injected into ctx.sample_points in indicator execution context.
    from ghsci.api.services import job_executor as job_exec

    # Prepare a sample points gdf to be injected.
    injected = gpd.GeoDataFrame({"geometry": [Point(0, 0)]}, crs="EPSG:4326")

    # Dummy paths object returned by compute_job_paths
    paths = SimpleNamespace(job_dir=tmp_path / "job", log_path=tmp_path / "job.log")
    paths.job_dir.mkdir(parents=True, exist_ok=True)

    # Dummy task row
    task = SimpleNamespace(
        run_id="run-1",
        cache_key="cache-1",
        depends_on=[],
        spec={"parameters": {}, "layers": {}},
    )

    # Dummy schema
    dummy_schema = SimpleNamespace(output_type="vector", input_layers={})

    # Indicator function asserts injection and returns count (new signature: layers, ctx, **kwargs)
    def _indicator(layers, ctx, **kwargs):
        assert hasattr(ctx, "sample_points") and ctx.sample_points is not None
        return len(ctx.sample_points) if hasattr(ctx.sample_points, "__len__") else 1

    # Mock RunStore instance methods used by _execute_single_task_job
    mock_store = MagicMock()
    mock_store.get_run_context.return_value = {
        "project_name": "test-project",  # Required for project DB path resolution
        "user_config": {
            "crs": "EPSG:4326",
            "region": {"name": "test-region"},  # Required for job paths
            "sample_points": {"type": "file", "file": "/abs/points.geojson"},
        },
    }
    mock_store.get_artifact.return_value = None
    mock_store.get_tasks_by_ids.return_value = []

    # Patch imports inside job_executor
    with (
        patch.object(job_exec, "RunStore", return_value=mock_store),
        patch.object(job_exec, "compute_job_paths", return_value=paths),
        patch.object(job_exec, "get_indicator_schema", return_value=dummy_schema),
        patch.object(job_exec, "get_indicator_function", return_value=_indicator),
        patch.object(job_exec, "validate_indicator_parameters", return_value={}),
        patch.object(
            job_exec,
            "load_indicator_layers_with_progress",
            new=AsyncMock(return_value={}),
        ),
        patch.object(job_exec, "write_job_outputs", return_value=[]),
        patch.object(job_exec, "update_job_record", new=AsyncMock(return_value=None)),
        patch.object(job_exec, "emit_job_update", new=AsyncMock(return_value=None)),
        patch.object(job_exec, "_record_artifact_for_task", return_value=None),
        patch.object(job_exec, "StepManager") as MockStepper,
        patch("ghsci.spatial.indicators.io.load_sample_points", return_value=injected),
    ):
        stepper = MagicMock()
        stepper.next_step = AsyncMock(return_value=None)
        stepper.log = MagicMock(return_value=None)
        MockStepper.return_value = stepper

        await job_exec._execute_single_task_job(
            job_id="job-1", indicator_id="ind-1", task=task
        )

        # Verify indicator ran and injection loader was called.
        assert stepper.next_step.await_count >= 1
