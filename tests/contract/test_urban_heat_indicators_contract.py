"""Tier 3 — the heat index through the real resolver and worker, on both engines.

Its sub-indices read observations with and without nulls, a feature attribute and the
valid share, and the index, the classes and the flag read one another's results.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
import shapely.wkb

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.indicators._analysed_cells import PLANAR_FRACTION_ATTRIBUTE
from ghsci.indicators.builtins.urban_heat import (
    CLASS_SLUG,
    GUHVI_SLUG,
    HEAT_SUB_INDICES,
    MOST_VULNERABLE_SLUG,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import ingestion_run, open_backend, open_project

#: Cells from coolest and greenest to hottest, the first mostly water.
CELLS = 6
OBSERVATIONS: dict[str, list[float | None]] = {
    "lst_c": [20.0, 30.0, 32.0, 34.0, 36.0, 40.0],
    "heat_land_share": [0.04, 1.0, 1.0, 1.0, 1.0, 1.0],
    "albedo": [0.3, 0.3, 0.25, 0.2, 0.15, 0.1],
    "ndvi_hot": [0.6, 0.6, 0.5, 0.4, 0.3, 0.1],
    "ndbi": [-0.3, -0.3, -0.1, 0.0, 0.1, 0.2],
    "lcz_rank": [1.0, 4.0, 8.0, 12.0, 14.0, 16.0],
    "pop_density": [0.0, 100.0, 1000.0, 2000.0, 4000.0, 8000.0],
    "popv_pct": [None, 10.0, 12.0, 14.0, 16.0, 20.0],
    "cdr": [None, 20.0, 22.0, 24.0, 26.0, 30.0],
    "shdi": [10.0, 10.0, 20.0, 30.0, 40.0, 50.0],
    "imr": [5.0, 5.0, 10.0, 20.0, 30.0, 40.0],
}


@pytest.fixture
def project_backend(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b, project_id).backend, project_id


def _seed(backend: Any) -> list[Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="grid_cell", geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="urban_heat",
        provider="derived",
        storage_type="raster",
        integration_role="custom",
        loader="urban_heat",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "heat",
            "attribution": "x",
            "license": "Unknown",
            "citations": [],
        },
    )
    run = ingestion_run(backend)
    rows = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=shapely.wkb.dumps(
                    sg.box(9.0 + i * 0.01, 45.0, 9.01 + i * 0.01, 45.01)
                )
                .hex()
                .upper(),
                source_record_ref=f"cell_{i}",
                attributes_json={PLANAR_FRACTION_ATTRIBUTE: 1.0},
                valid_from=datetime.now(UTC),
            )
            for i in range(CELLS)
        ]
    )
    backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=row.id,
                source_id=source.id,
                ingestion_run_id=run,
                attribute_key=key,
                value_type="numeric",
                value_numeric=value,
                quality_flag="ok" if value is not None else "null",
                valid_from=datetime.now(UTC),
            )
            for key, values in OBSERVATIONS.items()
            for row, value in zip(rows, values, strict=True)
        ]
    )
    return rows


@pytest.mark.contract
def test_from_the_inputs_to_the_most_vulnerable_cells(
    project_backend: tuple[Any, ProjectId],
) -> None:
    backend, project_id = project_backend
    rows = _seed(backend)
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )

    def run(slug: str) -> dict[Any, float]:
        result_set = worker.run_indicator(slug)
        assert result_set.status == "succeeded", slug
        return {
            row.feature_id: row.value_numeric
            for row in backend.indicator_result.list_results(result_set.id)
        }

    subs = [run(index.slug) for index in HEAT_SUB_INDICES]
    hot, sliver = rows[-1].id, rows[0].id
    assert subs[0][hot] == pytest.approx(100.0)
    assert subs[0][sliver] == 0.0  # 20 degrees set no range: 30 does, and it clamps
    assert subs[0][rows[3].id] == pytest.approx(40.0)
    assert subs[2][hot] == pytest.approx((30 + 50 + 40) / 3)
    index = run(GUHVI_SLUG)
    assert len(index) == CELLS
    assert index[hot] == pytest.approx(sum(sub[hot] for sub in subs) / 3)
    classes = run(CLASS_SLUG)
    assert classes[hot] == 5.0 and classes[sliver] == 1.0
    flags = run(MOST_VULNERABLE_SLUG)
    assert [flags[row.id] for row in rows] == [0, 0, 0, 0, 0, 100.0]
