"""In-memory ``ServingRepository``.

Reads project against the same in-process state the canonical
repositories own (Feature, Observation, IndicatorResult). Scenario
overlay reuses the existing helpers.

The DuckDB implementation queries the actual ``serving.*`` views;
this in-memory version composes from the canonical state.
"""

from __future__ import annotations

from typing import Any

from ghsci.storage.ids import ScenarioId
from ghsci.storage.interfaces.serving import (
    ServingComparisonRow,
    ServingFeatureRow,
    ServingIndicatorResultRow,
)


class InMemoryServingRepository:
    def __init__(
        self,
        *,
        feature_repo: Any,
        observation_repo: Any,
        indicator_result_repo: Any,
    ) -> None:
        self._features = feature_repo
        self._observations = observation_repo
        self._results = indicator_result_repo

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
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingIndicatorResultRow]:
        # Most-recent succeeded result_set per (indicator_slug, scenario_id)
        # wins — parity with serving.indicator_result_set_v (migration 0009).
        # A re-apply creates a NEW succeeded result_set; emitting rows from
        # every succeeded set would return duplicate feature_ids (and
        # double-count in compare). Pick the latest by completed_at, then
        # created_at, then id for a deterministic tie-break.
        candidates = [
            rs
            for rs in self._results._sets.values()  # noqa: SLF001 — canonical state
            if rs.indicator_slug == indicator_slug
            and rs.status == "succeeded"
            and rs.scenario_id == scenario_id
        ]
        out: list[ServingIndicatorResultRow] = []
        if candidates:
            latest = max(
                candidates,
                key=lambda rs: (
                    rs.completed_at or rs.created_at,
                    rs.created_at,
                    str(rs.id),
                ),
            )
            for r in self._results._rows.get(latest.id, []):  # noqa: SLF001
                if r.status != "ok":
                    continue
                out.append(
                    ServingIndicatorResultRow(
                        feature_id=r.feature_id,
                        indicator_slug=indicator_slug,
                        result_set_id=latest.id,
                        value_numeric=r.value_numeric,
                        value_text=r.value_text,
                        value_json=r.value_json,
                        unit=r.unit,
                        quality_flag=r.quality_flag,
                        computed_at=r.computed_at,
                    )
                )
        out.sort(key=lambda r: (r.computed_at, str(r.feature_id)))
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
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingComparisonRow]:
        baseline = {
            r.feature_id: r
            for r in self.list_current_indicator_results(
                indicator_slug=indicator_slug, scenario_id=None
            )
        }
        scen = {
            r.feature_id: r
            for r in self.list_current_indicator_results(
                indicator_slug=indicator_slug, scenario_id=scenario_id
            )
        }
        keys = baseline.keys() | scen.keys()
        out: list[ServingComparisonRow] = []
        for fid in sorted(keys, key=str):
            b = baseline.get(fid)
            s = scen.get(fid)
            delta = (
                None
                if b is None
                or s is None
                or b.value_numeric is None
                or s.value_numeric is None
                else s.value_numeric - b.value_numeric
            )
            out.append(
                ServingComparisonRow(
                    feature_id=fid,
                    indicator_slug=indicator_slug,
                    baseline_value_numeric=b.value_numeric if b else None,
                    scenario_value_numeric=s.value_numeric if s else None,
                    baseline_value_json=b.value_json if b else None,
                    scenario_value_json=s.value_json if s else None,
                    delta_numeric=delta,
                    scenario_id=scenario_id,
                )
            )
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


__all__ = ["InMemoryServingRepository"]
