"""In-memory ``ObservationRepository`` with current-row uniqueness RMW.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md`` ``curated.observation``:
at most one row with ``is_current = true`` per
``(feature_id, attribute_key)``. Repository-level RMW; same pattern
as ``InMemoryFeatureRepository``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage._fk import inactive_feature_ids_error, unknown_feature_ids_error
from ghsci.storage.ids import FeatureId, ObservationId, ScenarioId
from ghsci.storage.interfaces.observation import (
    ObservationRow,
    ObservationWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.scenario_overlay import apply_observation_overlay


class InMemoryObservationRepository:
    def __init__(self, scenarios: ScenarioRepository | None = None) -> None:
        self._rows: dict[ObservationId, ObservationRow] = {}
        self._scenarios: ScenarioRepository | None = scenarios
        # Wired by MemoryProjectBackend so the FK-validation path
        # can query curated.feature without an SQL backend (parity
        # with the DuckDB adapter, which queries the table directly).
        self._features: Any = None  # InMemoryFeatureRepository

    def _bind_scenarios(self, scenarios: ScenarioRepository) -> None:
        self._scenarios = scenarios

    def _bind_features(self, features: Any) -> None:
        self._features = features

    def bulk_upsert_current_observations(
        self, observations: Iterable[ObservationWrite]
    ) -> list[ObservationRow]:
        writes = list(observations)
        # App-layer FK validation: feature_id must exist (parity with the DuckDB
        # adapter; SQL FK dropped in migration 0002). Unconditional when there
        # are writes — a missing feature handle is a wiring bug, not a reason to
        # silently skip validation and diverge from DuckDB (which always checks).
        if writes:
            from ghsci.storage.errors import PreconditionFailedError

            if self._features is None:
                raise PreconditionFailedError(
                    "observation repository has no feature handle bound "
                    "(_bind_features); cannot validate feature_id references."
                )
            distinct = {w.feature_id for w in writes}
            missing = distinct - self._features.existing_ids(distinct)
            if missing:
                raise unknown_feature_ids_error("observation", missing)
            inactive = distinct - self._features.current_ids(distinct)
            if inactive:
                raise inactive_feature_ids_error("observation", inactive)

        inserted: list[ObservationRow] = []
        now = datetime.now(UTC)

        for write in writes:
            identity = (write.feature_id, write.attribute_key)

            # Retire existing current rows matching the identity.
            for row_id, row in list(self._rows.items()):
                if row.is_current and (row.feature_id, row.attribute_key) == identity:
                    self._rows[row_id] = row.model_copy(
                        update={"valid_to": now, "is_current": False}
                    )

            new_row = ObservationRow(
                id=ObservationId(uuid4()),
                feature_id=write.feature_id,
                source_id=write.source_id,
                ingestion_run_id=write.ingestion_run_id,
                attribute_key=write.attribute_key,
                value_type=write.value_type,
                value_numeric=write.value_numeric,
                value_text=write.value_text,
                value_json=write.value_json,
                unit=write.unit,
                quality_flag=write.quality_flag,
                confidence=write.confidence,
                lineage_json=dict(write.lineage_json or {}),
                valid_from=write.valid_from,
                valid_to=None,
                is_current=True,
                created_at=now,
            )
            self._rows[new_row.id] = new_row
            inserted.append(new_row)

        return inserted

    def retire_current_for_retired_features(self) -> None:
        """Retire current observations whose feature row is no longer current."""
        if self._features is None:
            return
        now = datetime.now(UTC)
        for row_id, row in list(self._rows.items()):
            if not row.is_current:
                continue
            feature = self._features._rows.get(row.feature_id)  # noqa: SLF001
            if feature is None or not feature.is_current:
                self._rows[row_id] = row.model_copy(
                    update={"valid_to": now, "is_current": False}
                )

    def list_current_observations(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ObservationRow]:
        rows = [
            r
            for r in self._rows.values()
            if r.is_current and r.attribute_key == attribute_key
        ]
        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_observation_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                attribute_key=attribute_key,
            )
        # Filter to observations whose feature is of the requested type —
        # parity with the DuckDB adapter's ``JOIN curated.feature ON ...
        # f.type_slug = ?``. The feature repo is wired by
        # MemoryProjectBackend. Applied after the overlay so scenario rows
        # are constrained to the requested type too. Without this, the same
        # attribute_key on two feature types collides and indicators read a
        # superset (memory passes, DuckDB diverges).
        if self._features is not None:
            feat_rows = self._features._rows  # noqa: SLF001
            rows = [
                r
                for r in rows
                if (fr := feat_rows.get(r.feature_id)) is not None
                and fr.is_current
                and fr.type_slug == feature_type_slug
            ]
        rows.sort(key=lambda r: (r.created_at, str(r.id)))

        if cursor is not None:
            for index, row in enumerate(rows):
                if str(row.id) == cursor:
                    rows = rows[index + 1 :]
                    break
            else:
                return []

        if limit is not None:
            rows = rows[:limit]
        return rows

    def list_current_values(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        include_nulls: bool = False,
    ) -> dict[FeatureId, float | None]:
        rows = self.list_current_observations(
            attribute_key=attribute_key,
            feature_type_slug=feature_type_slug,
            scenario_id=scenario_id,
        )
        if include_nulls:
            return {r.feature_id: r.value_numeric for r in rows}
        return {
            r.feature_id: r.value_numeric for r in rows if r.value_numeric is not None
        }

    def list_for_feature(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> list[ObservationRow]:
        rows = [
            r
            for r in self._rows.values()
            if r.is_current and r.feature_id == feature_id
        ]
        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_observation_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                feature_id=feature_id,
            )
        return sorted(rows, key=lambda r: r.attribute_key)


__all__ = ["InMemoryObservationRepository"]
