"""Tier 3 — the green-space indicators' inputs through the real resolver and worker.

The LPUGS producers read the greenness loader's ``ndvi_green`` flag beside the open
spaces, and green cover reads ``green_share``, a row on the region and a layer on the
grid: all must resolve, on both engines, to the per-feature value maps the kernels
expect.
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
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators.builtins.accessibility import destination_rows
from ghsci.indicators.builtins.destinations import ROUTED, distance_slug
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.grid import write_grid, write_layer

LPUGS = next(d for d in ROUTED if d.key == "large_public_green_space")


@pytest.fixture
def project_backend(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b, project_id).backend, project_id


def _seed(
    backend: Any, slug: str, geoms: list[Any], obs: dict[str, list[float | None]]
) -> list[Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=slug, name=slug, geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name=slug,
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader=slug,
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": slug,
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
                type_slug=slug,
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=shapely.wkb.dumps(g).hex().upper(),
                source_record_ref=f"{slug}_{i}",
                attributes_json={"area_ha": 2.0},
                valid_from=datetime.now(UTC),
            )
            for i, g in enumerate(geoms)
        ]
    )
    backend.observation.write_current_observations(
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
            for key, values in obs.items()
            for row, value in zip(rows, values, strict=True)
        ]
    )
    return rows


def _boxes(n: int) -> list[Any]:
    return [
        sg.box(-15.43 + 0.002 * i, 28.10, -15.429 + 0.002 * i, 28.101) for i in range(n)
    ]


@pytest.mark.contract
def test_lpugs_routes_to_the_green_open_spaces_only(
    project_backend: tuple[Any, ProjectId],
) -> None:
    backend, _ = project_backend
    green, grey, unseen = _seed(
        backend, "open_space", _boxes(3), {"ndvi_green": [1.0, 0.0, None]}
    )
    spec = indicator_registry.get_spec(distance_slug(LPUGS.key))
    resolved = InputResolver(backend, indicator_registry).resolve(
        spec, scenario_id=None
    )
    flags = resolved["destination_flags"].data
    assert dict(flags) == {green.id: 1.0, grey.id: 0.0}  # the null is dropped in SQL
    inputs = {alias: r.data for alias, r in resolved.items()}
    assert [row.id for row in destination_rows(inputs, LPUGS)] == [green.id]


@pytest.mark.contract
def test_green_cover_through_the_worker(project_backend: tuple[Any, ProjectId]) -> None:
    backend, project_id = project_backend
    [region] = _seed(backend, "region", _boxes(1), {"green_share": [0.4235]})
    cells = write_grid(backend, {"a": (0, 0), "b": (0, 1)})
    write_layer(backend, "green_share", {cells["a"]: 0.25, cells["b"]: None})
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )
    result_set = worker.run_indicator("green_cover_pct")
    assert result_set.status == "succeeded"
    [row] = backend.indicator_result.list_results(result_set.id)
    assert row.feature_id == region.id
    assert row.value_numeric == pytest.approx(42.35)

    on_grid = worker.run_indicator("grid_green_cover_pct")
    assert {
        r.feature_id: r.value_numeric
        for r in backend.indicator_result.list_results(on_grid.id)
    } == {cells["a"]: 25.0}
