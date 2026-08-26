"""Postgres ``ServingRepository`` — read-only access to the serving views.

Same composition as the baseline: features route through the canonical
FeatureRepository (which already applies the scenario overlay), indicator
reads go to the two serving views ported in migration 0002. The views are
project-wide under ADR 0008 D1, so every read filters on ``project_id`` —
the one column the baseline's per-project database never needed.

Cursor + limit are applied in Python after the fetch, as on DuckDB: the
cursor slice must not truncate a SQL-LIMIT'd page, which would short-page
or empty-page the result silently.
"""

from __future__ import annotations

from typing import Any

from ghsci.storage.ids import (
    FeatureId,
    IndicatorResultSetId,
    ProjectId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureRepository
from ghsci.storage.interfaces.serving import (
    ServingComparisonRow,
    ServingFeatureRow,
    ServingIndicatorResultRow,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor


def _sliced(rows: list[Any], cursor: str | None, limit: int | None) -> list[Any]:
    """The shared post-fetch pagination: everything after ``cursor`` (empty if
    the cursor is unknown), then ``limit``."""
    if cursor is not None:
        for index, row in enumerate(rows):
            if str(row.feature_id) == cursor:
                rows = rows[index + 1 :]
                break
        else:
            return []
    if limit is not None:
        rows = rows[: int(limit)]
    return rows


class PostgresServingRepository:
    def __init__(
        self,
        connections: PostgresConnections,
        project_id: ProjectId,
        *,
        feature_repo: FeatureRepository,
    ) -> None:
        self._connections = connections
        self._project_id = project_id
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
        scen_clause = (
            "scenario_id IS NULL" if scenario_id is None else "scenario_id = %s"
        )
        scen_params: list[Any] = [] if scenario_id is None else [str(scenario_id)]
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "SELECT feature_id, indicator_slug, result_set_id, "
                "       value_numeric, value_text, value_json, unit, "
                "       quality_flag, computed_at "
                "FROM indicator_result_current_v "
                f"WHERE project_id = %s AND indicator_slug = %s AND {scen_clause} "
                "AND network_mode = %s "
                "ORDER BY computed_at, feature_id",
                (self._project_id, indicator_slug, *scen_params, network_mode),
            )
            fetched = cur.fetchall()
        rows = [
            ServingIndicatorResultRow(
                feature_id=FeatureId(d["feature_id"]),
                indicator_slug=d["indicator_slug"],
                result_set_id=IndicatorResultSetId(d["result_set_id"]),
                network_mode=network_mode,
                value_numeric=d["value_numeric"],
                value_text=d["value_text"],
                value_json=d["value_json"],
                unit=d["unit"],
                quality_flag=d["quality_flag"],
                computed_at=d["computed_at"],
            )
            for d in fetched
        ]
        return _sliced(rows, cursor, limit)

    def list_indicator_compare(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId,
        network_mode: str,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingComparisonRow]:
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
        return _sliced(rows, cursor, limit)


__all__ = ["PostgresServingRepository"]
