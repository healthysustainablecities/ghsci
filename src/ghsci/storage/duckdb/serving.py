"""DuckDB-backed ``ServingRepository``: the baseline-vs-scenario comparison
read over ``serving.indicator_result_compare_v``."""

from __future__ import annotations

import json
from typing import Any

import duckdb

from ghsci.storage.ids import FeatureId, ScenarioId
from ghsci.storage.interfaces.serving import ServingComparisonRow


class DuckdbServingRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def list_indicator_compare(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId,
        network_mode: str,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingComparisonRow]:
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
        if cursor is not None:
            for index, row in enumerate(out):
                if str(row.feature_id) == cursor:
                    out = out[index + 1 :]
                    break
            else:
                return []
        if limit is not None:
            out = out[: int(limit)]
        return out


__all__ = ["DuckdbServingRepository"]
