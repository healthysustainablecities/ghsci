"""A succeeded grid-cell result set in a project database, for the routes
that read one.

Straight at the repositories rather than through a run: what is under test is
how the values are served, and computing an indicator is a slow and unrelated
way to obtain a row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.ids import ConfigSnapshotId, TaskId
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from tests._support.grid import write_grid, write_layer

_NOW = datetime.now(UTC)
SLUG = "population_per_sqkm"


def seed_grid_result_set(
    pb: Any, values: list[float | None], population: list[float] | None = None
) -> tuple[Any, list[Any]]:
    """One grid cell per value and a succeeded ``population_per_sqkm`` result
    set over them, in the project backend ``pb``; with ``population``, each
    cell's ``population_total`` too. Returns ``(result_set_id, [feature_ids])``,
    the ids in the order of ``values``."""
    # DuckDB enforces result_set.indicator_slug → indicator definition FK.
    pb.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug=SLUG,
                    name="Population per sqkm",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="tests:fake",
                    result_grain="grid_cell",
                    value_type="numeric",
                    synced_at=_NOW,
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash="results_api_contract",
        )
    )
    cells = {f"cell_{i}": (0, i) for i in range(len(values))}
    stored = write_grid(pb, cells)
    fids = [stored[name] for name in cells]
    if population is not None:
        write_layer(pb, "population_total", dict(zip(fids, population, strict=True)))
    rs = pb.indicator_result.open_result_set(
        indicator_slug=SLUG,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="v1",
    )
    pb.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=fid,
                value_type="numeric",
                value_numeric=v,
                quality_flag="ok" if v is not None else "null",
                computed_at=_NOW,
            )
            for fid, v in zip(fids, values, strict=True)
        ],
    )
    pb.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=_NOW
    )
    return rs.id, fids
