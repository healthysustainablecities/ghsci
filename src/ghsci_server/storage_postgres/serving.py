"""Postgres ``ServingRepository`` — the baseline-vs-scenario comparison read
over ``indicator_result_compare_v`` (ported in migration 0002). The view is
project-wide under ADR 0008 D1, so the read filters on ``project_id`` — the
one column the baseline's per-project database never needed.

The results on the grid are two layers, compared in Python (``compare_grid_results``).

Cursor + limit are applied in Python after the fetch, as on DuckDB: the
cursor slice must not truncate a SQL-LIMIT'd page, which would short-page
or empty-page the result silently.
"""

from __future__ import annotations

from ghsci.storage.grid_layers import GridLayers, compare_grid_results
from ghsci.storage.ids import FeatureId, ProjectId, ScenarioId
from ghsci.storage.interfaces.indicator_result import IndicatorResultRepository
from ghsci.storage.interfaces.serving import ServingComparisonRow
from ghsci.storage.row_mapping import page_of
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor


class PostgresServingRepository:
    def __init__(
        self,
        connections: PostgresConnections,
        project_id: ProjectId,
        results: IndicatorResultRepository,
        grid_layers: GridLayers,
    ) -> None:
        self._connections = connections
        self._project_id = project_id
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
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "SELECT feature_id, indicator_slug, scenario_id, "
                "       baseline_value_numeric, scenario_value_numeric, "
                "       baseline_value_json, scenario_value_json, delta_numeric "
                "FROM indicator_result_compare_v "
                "WHERE project_id = %s AND indicator_slug = %s "
                "AND scenario_id = %s AND network_mode = %s "
                "ORDER BY feature_id",
                (self._project_id, indicator_slug, str(scenario_id), network_mode),
            )
            fetched = cur.fetchall()
        rows = [
            ServingComparisonRow(
                feature_id=FeatureId(d["feature_id"]),
                indicator_slug=d["indicator_slug"],
                scenario_id=ScenarioId(d["scenario_id"]),
                baseline_value_numeric=d["baseline_value_numeric"],
                scenario_value_numeric=d["scenario_value_numeric"],
                baseline_value_json=d["baseline_value_json"],
                scenario_value_json=d["scenario_value_json"],
                delta_numeric=d["delta_numeric"],
            )
            for d in fetched
        ]
        return page_of(rows, cursor, limit)


__all__ = ["PostgresServingRepository"]
