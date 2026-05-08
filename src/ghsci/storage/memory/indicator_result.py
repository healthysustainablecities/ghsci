"""In-memory ``IndicatorResultRepository``.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md``: the duplicate-run
guard rejects ``open_result_set`` if a ``running``/``succeeded`` row
already exists for ``(indicator_slug, input_fingerprint, scenario_id)``.
Pairs with ``ScenarioRepository`` — opening a scenario-tagged result_set
flags the scenario as referenced (immutability lock).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from ghsci.storage.errors import DuplicateRunError, NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IndicatorResultSetId,
    IngestionRunId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRow,
    IndicatorResultSetRow,
)
from ghsci.storage.memory.feature import InMemoryFeatureRepository
from ghsci.storage.memory.scenario import InMemoryScenarioRepository


class InMemoryIndicatorResultRepository:
    def __init__(
        self,
        scenarios: InMemoryScenarioRepository | None = None,
        features: InMemoryFeatureRepository | None = None,
    ) -> None:
        self._sets: dict[IndicatorResultSetId, IndicatorResultSetRow] = {}
        self._rows: dict[IndicatorResultSetId, list[IndicatorResultRow]] = {}
        self._scenarios = scenarios
        self._features = features

    def open_result_set(
        self,
        *,
        indicator_slug: str,
        task_id: TaskId,
        scenario_id: ScenarioId | None,
        config_snapshot_id: ConfigSnapshotId,
        parameters_hash: str,
        parameters_json: dict[str, Any],
        input_fingerprint: str,
        code_version: str,
        source_ingestion_run_id: IngestionRunId | None = None,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        existing = self.find_active_result_set(
            indicator_slug=indicator_slug,
            input_fingerprint=input_fingerprint,
            scenario_id=scenario_id,
        )
        if existing is not None:
            raise DuplicateRunError(
                f"indicator_result_set already exists for slug={indicator_slug!r} "
                f"fingerprint={input_fingerprint!r} scenario={scenario_id}",
                context={
                    "indicator_slug": indicator_slug,
                    "input_fingerprint": input_fingerprint,
                    "scenario_id": str(scenario_id) if scenario_id else None,
                    "existing_id": str(existing.id),
                },
            )

        new_row = IndicatorResultSetRow(
            id=IndicatorResultSetId(uuid4()),
            indicator_slug=indicator_slug,
            task_id=task_id,
            scenario_id=scenario_id,
            source_ingestion_run_id=source_ingestion_run_id,
            config_snapshot_id=config_snapshot_id,
            parameters_hash=parameters_hash,
            parameters_json=dict(parameters_json or {}),
            input_fingerprint=input_fingerprint,
            code_version=code_version,
            status="running",
            lineage_json=dict(lineage_json or {}),
            created_at=datetime.now(UTC),
        )
        self._sets[new_row.id] = new_row
        self._rows[new_row.id] = []

        # Slice 7 wires the scenario-immutability hook: any
        # indicator_result_set referencing a scenario locks that
        # scenario from further delta appends.
        if scenario_id is not None and self._scenarios is not None:
            self._scenarios._mark_referenced(scenario_id)  # noqa: SLF001

        return new_row

    def write_indicator_results(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
    ) -> int:
        if result_set_id not in self._sets:
            raise NotFoundError(str(result_set_id))
        materialized = list(rows)

        # Application-layer FK validation for feature_id (parity with
        # the DuckDB adapter; SQL FK was dropped in migration 0006).
        if self._features is not None and materialized:
            distinct_fids = {r.feature_id for r in materialized}
            existing_fids = {
                fid
                for fid in distinct_fids
                if fid in self._features._rows  # noqa: SLF001
            }
            missing = distinct_fids - existing_fids
            if missing:
                raise NotFoundError(
                    f"indicator_result references {len(missing)} unknown "
                    f"feature_id(s); first: {next(iter(missing))!r}",
                )

        self._rows[result_set_id].extend(materialized)
        return len(materialized)

    def complete_result_set(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        existing = self._sets.get(result_set_id)
        if existing is None:
            raise NotFoundError(str(result_set_id))
        updated = existing.model_copy(
            update={
                "status": status,
                "completed_at": completed_at,
                "lineage_json": (
                    dict(lineage_json)
                    if lineage_json is not None
                    else existing.lineage_json
                ),
            }
        )
        self._sets[result_set_id] = updated
        return updated

    def get_result_set(
        self, result_set_id: IndicatorResultSetId
    ) -> IndicatorResultSetRow:
        try:
            return self._sets[result_set_id]
        except KeyError as exc:
            raise NotFoundError(str(result_set_id)) from exc

    def find_active_result_set(
        self,
        *,
        indicator_slug: str,
        input_fingerprint: str,
        scenario_id: ScenarioId | None,
    ) -> IndicatorResultSetRow | None:
        for r in self._sets.values():
            if (
                r.indicator_slug == indicator_slug
                and r.input_fingerprint == input_fingerprint
                and r.scenario_id == scenario_id
                and r.status in ("running", "succeeded")
            ):
                return r
        return None

    def find_current_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
    ) -> IndicatorResultSetRow | None:
        candidates = [
            r
            for r in self._sets.values()
            if r.indicator_slug == indicator_slug
            and r.scenario_id == scenario_id
            and r.status == "succeeded"
        ]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda r: r.completed_at or datetime.min.replace(tzinfo=UTC),
        )

    def list_results(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[IndicatorResultRow]:
        if result_set_id not in self._sets:
            raise NotFoundError(str(result_set_id))
        rows = list(self._rows[result_set_id])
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


__all__ = ["InMemoryIndicatorResultRepository"]
