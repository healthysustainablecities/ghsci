"""Tier 4 — a region's plain (unweighted) mean through the indicator worker.

The three cells of ``test_city_weights_worker`` with B at 300 people: A (100 people, wholly
inside, value 10), B (300 people, half inside, value 20) and C (300 people, wholly inside, no
value). ghsci's own weighted mean is (10·100 + 20·150) / 250 = 16 and legacy's
(10·100 + 20·300) / 700 = 10, so an unweighted mean cannot pass for either. Legacy
GHSCI's city table also holds the plain mean of its grid columns (``gdf_grid[...].mean()``,
pandas skipping NaN): every cell with a value counts once, whatever its people, its share
inside the region or the methodology: (10 + 20) / 2 = 15. The baseline (SQL) path and the
scenario (Python) path must say the same, and differ from the population-weighted figure.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.indicators._metric_labels import Topic
from ghsci.indicators.builtins._rollups import Rollup, _build
from ghsci.indicators.decorator import indicator
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from tests._support.duckdb_backend import duckdb_backend
from tests.integration.test_city_weights_worker import (
    CELLS,
    _register,
    _restore_indicator_registry,  # noqa: F401  (autouse fixture)
    _seed,
)

pytestmark = pytest.mark.integration


def _register_unweighted_region() -> None:
    """The grid indicator of the weights test plus the real unweighted rollup over it."""
    _register()
    kwargs, kernel = _build(
        Rollup(
            base_slug="m41_grid",
            to_grain="region",
            slug="m42_region",
            name="region mean",
            unit="x",
            valid_max=1000.0,
            weighting="none",
            category=Topic.ACCESS,
        )
    )
    indicator(**kwargs)(kernel)


@pytest.mark.parametrize(
    "scenario", [False, True], ids=["baseline_sql", "scenario_python"]
)
@pytest.mark.parametrize("methodology", ["legacy_v0", "v1", "legacy_v4_16"])
def test_the_unweighted_regional_mean_counts_every_cell_with_a_value_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    methodology: str,
    scenario: bool,
) -> None:
    monkeypatch.setitem(CELLS, "B", (300.0, 0.5, 20.0))
    with duckdb_backend(tmp_path) as root:
        project_id, snapshot_id = ProjectId(uuid4()), ConfigSnapshotId(uuid4())
        backend = root.open_project_backend(project_id)
        region = _seed(backend)
        _register_unweighted_region()
        backend.indicator_catalog.sync(indicator_registry.to_manifest())
        scenario_id = (
            backend.scenario.create_scenario(
                project_id=project_id, name="overlay", config_snapshot_id=snapshot_id
            )
            if scenario
            else None
        )
        worker = IndicatorWorker(
            project_backend=backend,
            project_id=project_id,
            config_snapshot_id=snapshot_id,
            registry=indicator_registry,
            scratch_dir=tmp_path,
        )
        worker.run_indicator(
            "m41_grid", scenario_id=scenario_id, methodology=methodology
        )
        rs = worker.run_indicator(
            "m42_region", scenario_id=scenario_id, methodology=methodology
        )
        rows = {
            r.feature_id: r.value_numeric
            for r in backend.indicator_result.list_results(rs.id)
        }
        assert list(rows) == [region.id]
        assert rows[region.id] == 15.0
