"""In-memory ``FeatureRepository`` with current-row uniqueness RMW.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md`` ``curated.feature``:
at most one row with ``is_current = true`` per
``(feature_type_id, source_id, source_record_ref)``. The repository
enforces this at the application layer via read-modify-write
(retire-old + insert-new in one logical transaction).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FeatureId, ScenarioId
from ghsci.storage.interfaces.feature import FeatureRow, FeatureWrite


class InMemoryFeatureRepository:
    def __init__(self) -> None:
        self._rows: dict[FeatureId, FeatureRow] = {}

    def _identity(self, write: FeatureWrite) -> tuple[Any, Any, str]:
        return (write.feature_type_id, write.source_id, write.source_record_ref)

    def bulk_insert_features(
        self, features: Iterable[FeatureWrite]
    ) -> list[FeatureRow]:
        inserted: list[FeatureRow] = []
        now = datetime.now(UTC)

        for write in features:
            identity = self._identity(write)

            # Retire any existing current row with the same identity.
            for row_id, row in list(self._rows.items()):
                if (
                    row.is_current
                    and (row.feature_type_id, row.source_id, row.source_record_ref)
                    == identity
                ):
                    self._rows[row_id] = row.model_copy(
                        update={"valid_to": now, "is_current": False}
                    )

            new_row = FeatureRow(
                id=FeatureId(uuid4()),
                feature_type_id=write.feature_type_id,
                type_slug=write.type_slug,
                source_id=write.source_id,
                ingestion_run_id=write.ingestion_run_id,
                geometry_wkb_hex=write.geometry_wkb_hex,
                name=write.name,
                source_record_ref=write.source_record_ref,
                attributes_json=dict(write.attributes_json or {}),
                valid_from=write.valid_from,
                valid_to=None,
                is_current=True,
                created_at=now,
            )
            self._rows[new_row.id] = new_row
            inserted.append(new_row)

        return inserted

    def get(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> FeatureRow:
        if scenario_id is not None:
            # Scenario overlay reads land in M4 slice 6 alongside
            # ScenarioRepository.resolve_ancestor_chain. Until then
            # callers must omit scenario_id (or pass None) to read
            # baseline.
            raise NotImplementedError(
                "scenario_id reads land in M4 slice 6 (Scenario overlay)."
            )
        try:
            return self._rows[feature_id]
        except KeyError as exc:
            raise NotFoundError(str(feature_id)) from exc

    def list_current_features(
        self,
        *,
        feature_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[FeatureRow]:
        if scenario_id is not None:
            raise NotImplementedError(
                "scenario_id reads land in M4 slice 6 (Scenario overlay)."
            )

        rows = [r for r in self._rows.values() if r.is_current]
        if feature_type_slug is not None:
            rows = [r for r in rows if r.type_slug == feature_type_slug]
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


__all__ = ["InMemoryFeatureRepository"]
