"""A succeeded grid-cell result set in a project database, for the routes
that read one.

Straight at the repositories rather than through a run: what is under test is
how the values are served, and computing an indicator is a slow and unrelated
way to obtain a result.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import numpy as np

from ghsci.orchestration.rasters import grid_raster_keys
from ghsci.spatial.grid_file import STATE_OF
from ghsci.storage.grid_layers import result_set_values
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultGenerationId,
    TaskId,
)
from ghsci.storage.interfaces.feature import block_rule
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from tests._support.grid import write_grid, write_layer

_NOW = datetime.now(UTC)
SLUG = "population_per_sqkm"


def seed_definition(pb: Any) -> None:
    """DuckDB enforces result_set.indicator_slug -> indicator definition."""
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


def open_set(pb: Any, slug: str = SLUG, **identity: Any) -> Any:
    """A new ``running`` result set of ``slug``."""
    return pb.indicator_result.open_result_set(
        **{
            "indicator_slug": slug,
            "task_run_id": TaskId(uuid4()),
            "scenario_id": None,
            "config_snapshot_id": ConfigSnapshotId(uuid4()),
            "parameters_hash": "h",
            "parameters_json": {},
            "input_fingerprint": str(uuid4()),
            "code_version": "v1",
            **identity,
        }
    )


def complete_on_grid(
    pb: Any,
    result_set_id: Any,
    values: Mapping[FeatureId, float | None],
    flags: Mapping[FeatureId, Any] | None = None,
) -> Any:
    """Store ``values`` as the layer of an open set, as the worker does."""
    layer = pb.grid_layers.put_result(
        list(values),
        np.array([math.nan if v is None else v for v in values.values()]),
        flags,
    )
    return pb.indicator_result.complete_result_set(
        result_set_id,
        status="succeeded",
        completed_at=datetime.now(UTC),
        grid_layer=layer,
    )


def seed_grid_result_set(
    pb: Any, values: list[float | None], population: list[float] | None = None
) -> tuple[Any, list[Any]]:
    """One grid cell per value and a succeeded ``population_per_sqkm`` result
    set over them, in the project backend ``pb``; with ``population``, each
    cell's ``population_total`` too. Returns ``(result_set_id, [feature_ids])``,
    the ids in the order of ``values``."""
    seed_definition(pb)
    cells = {f"cell_{i}": (0, i) for i in range(len(values))}
    stored = write_grid(pb, cells)
    fids = [stored[name] for name in cells]
    if population is not None:
        write_layer(pb, "population_total", dict(zip(fids, population, strict=True)))
    rs = open_set(pb)
    complete_on_grid(pb, rs.id, dict(zip(fids, values, strict=True)))
    return rs.id, fids


def publish(pb: Any, *sets: Any) -> None:
    """Make ``sets``, of one scenario and travel mode, the current ones."""
    pb.indicator_result.publish_generation(
        generation_id=IndicatorResultGenerationId(uuid4()),
        scenario_id=sets[0].scenario_id,
        network_mode=sets[0].network_mode,
        config_snapshot_id=sets[0].config_snapshot_id,
        result_set_ids=[result_set.id for result_set in sets],
        published_at=datetime.now(UTC),
    )


def stored_values(pb: Any, result_set: Any) -> dict[FeatureId, float | None]:
    """Every value of a result set, or of its id; a null is ``None``."""
    if isinstance(result_set, UUID):
        result_set = pb.indicator_result.get_result_set(result_set)
    return result_set_values(pb, result_set, include_nulls=True)


def stored_flags(pb: Any, result_set: Any) -> dict[FeatureId, str]:
    """The quality flag of every square a result on the grid has a record for."""
    flag_of = {state: flag for flag, state in STATE_OF.items()}
    squares = pb.grid_layers._result_squares(result_set)
    return {
        fid: flag_of[state]
        for fid, state in zip(
            squares.values(include_nulls=True), squares.state.tolist(), strict=True
        )
    }


def raster_key(pb: Any, result_set_id: Any) -> str | None:
    """The key of the map's raster of a result on the grid."""
    result_set = pb.indicator_result.get_result_set(result_set_id)
    definition = pb.indicator_catalog.get(result_set.indicator_slug)
    rule = block_rule(definition.unit, definition.aggregation_method)
    return grid_raster_keys(pb, [(result_set, rule)]).get(result_set_id)
