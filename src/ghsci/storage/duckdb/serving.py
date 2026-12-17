"""DuckDB-backed ``ServingRepository``: the baseline-vs-scenario comparison
read over ``serving.indicator_result_compare_v``, and over two layers for a result on the
grid."""

from __future__ import annotations

import json
from typing import Any

import duckdb

from ghsci.storage.grid_layers import GridLayers, compare_grid_results
from ghsci.storage.ids import FeatureId, ScenarioId
from ghsci.storage.interfaces.indicator_result import IndicatorResultRepository
from ghsci.storage.interfaces.serving import ServingComparisonRow
from ghsci.storage.row_mapping import page_of


class DuckdbServingRepository:
    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        results: IndicatorResultRepository,
        grid_layers: GridLayers,
    ) -> None:
        self._con = connection
        self._results = results
        self._grid_layers = grid_layers

    def list_indicator_compare(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId,
        network_mode: str,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingComparisonRow]:
        on_grid = compare_grid_results(
            self._results,
            self._grid_layers,
            indicator_slug=indicator_slug,
            scenario_id=scenario_id,
            network_mode=network_mode,
        )
        if on_grid is not None:
            return page_of(on_grid, cursor, limit)
        # Cursor + limit applied in Python after the fetch so that the
        # ``cursor`` slice doesn't truncate a SQL-LIMIT'd page (which
        # would short-page or empty-page the result silently).
        sql = (
            "SELECT feature_id, indicator_slug, scenario_id, "
            "       baseline_value_numeric, scenario_value_numeric, "
            "       baseline_value_json, scenario_value_json, delta_numeric "
            "FROM serving.indicator_result_compare_v "
            "WHERE indicator_slug = ? AND scenario_id = ? AND network_mode = ? "
            "ORDER BY feature_id"
        )
        params: list[Any] = [indicator_slug, str(scenario_id), network_mode]
        rows = self._con.execute(sql, params).fetchall()
        out = [
            ServingComparisonRow(
                feature_id=FeatureId(r[0]),
                indicator_slug=r[1],
                scenario_id=ScenarioId(r[2]),
                baseline_value_numeric=r[3],
                scenario_value_numeric=r[4],
                baseline_value_json=(
                    json.loads(r[5]) if isinstance(r[5], str) else r[5]
                ),
                scenario_value_json=(
                    json.loads(r[6]) if isinstance(r[6], str) else r[6]
                ),
                delta_numeric=r[7],
            )
            for r in rows
        ]
        return page_of(out, cursor, limit)


__all__ = ["DuckdbServingRepository"]
