"""DuckDB-backed ``ServingRepository``.

Reads ``serving.feature_v`` directly for baseline; routes scenario_id
through the canonical FeatureRepository (which already applies scenario
overlay) so the v1 view-vs-overlay split stays consistent.

For indicator results we read ``serving.indicator_result_current_v``;
for comparison ``serving.indicator_result_compare_v``.
"""

from __future__ import annotations

import json
from typing import Any

import duckdb

from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.ids import (
    FeatureId,
    IndicatorResultSetId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureRepository
from ghsci.storage.interfaces.serving import (
    ServingComparisonRow,
    ServingFeatureRow,
    ServingIndicatorResultRow,
)


class DuckdbServingRepository:
    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        *,
        feature_repo: FeatureRepository,
    ) -> None:
        self._con = connection
        self._features = feature_repo

    def list_features(
        self,
        *,
        feature_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingFeatureRow]:
        rows = self._features.list_current_features(
            feature_type_slug=feature_type_slug,
            scenario_id=scenario_id,
            limit=limit,
            cursor=cursor,
        )
        return [
            ServingFeatureRow(
                feature_id=r.id,
                type_slug=r.type_slug,
                geometry_wkb_hex=r.geometry_wkb_hex,
                attributes_json=dict(r.attributes_json or {}),
            )
            for r in rows
        ]

    def list_current_indicator_results(
        self,
        *,
        indicator_slug: str,
        network_mode: str,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingIndicatorResultRow]:
        # Cursor + limit applied in Python after the fetch so that the
        # ``cursor`` slice doesn't truncate a SQL-LIMIT'd page (which
        # would short-page or empty-page the result silently).
        if scenario_id is None:
            sql = (
                "SELECT feature_id, indicator_slug, result_set_id, "
                "       value_numeric, value_text, value_json, unit, "
                "       quality_flag, computed_at "
                "FROM serving.indicator_result_current_v "
                "WHERE indicator_slug = ? AND scenario_id IS NULL "
                "AND network_mode = ? "
                "ORDER BY computed_at, feature_id"
            )
            params: list[Any] = [indicator_slug, network_mode]
        else:
            sql = (
                "SELECT feature_id, indicator_slug, result_set_id, "
                "       value_numeric, value_text, value_json, unit, "
                "       quality_flag, computed_at "
                "FROM serving.indicator_result_current_v "
                "WHERE indicator_slug = ? AND scenario_id = ? "
                "AND network_mode = ? "
                "ORDER BY computed_at, feature_id"
            )
            params = [indicator_slug, str(scenario_id), network_mode]

        rows = self._con.execute(sql, params).fetchall()
        out = [
            ServingIndicatorResultRow(
                feature_id=FeatureId(r[0]),
                indicator_slug=r[1],
                result_set_id=IndicatorResultSetId(r[2]),
                network_mode=network_mode,
                value_numeric=r[3],
                value_text=r[4],
                value_json=json.loads(r[5]) if isinstance(r[5], str) else r[5],
                unit=r[6],
                quality_flag=r[7],
                computed_at=_aware(r[8]),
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

    def list_indicator_compare(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId,
        network_mode: str,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingComparisonRow]:
        # Cursor + limit applied in Python (see list_current_indicator_results).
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
