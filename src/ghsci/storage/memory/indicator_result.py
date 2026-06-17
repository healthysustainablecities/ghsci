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

from ghsci.storage._fk import unknown_feature_ids_error
from ghsci.storage.errors import (
    DuplicateRunError,
    NotFoundError,
    PreconditionFailedError,
)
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
        relationships: Any = None,
    ) -> None:
        self._sets: dict[IndicatorResultSetId, IndicatorResultSetRow] = {}
        self._rows: dict[IndicatorResultSetId, list[IndicatorResultRow]] = {}
        self._scenarios = scenarios
        self._features = features
        # Relationships handle is optional — only the
        # ``aggregate_by_parent`` SQL-pushdown analogue needs it.
        self._relationships = relationships
        # Observation handle is wired in by the backend after
        # construction (weighted-mean pushdown reads per-feature
        # weights); only that path consults it.
        self._observation_repo: Any = None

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
        network_mode: str | None = None,
        source_ingestion_run_id: IngestionRunId | None = None,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        existing = self.find_active_result_set(
            indicator_slug=indicator_slug,
            input_fingerprint=input_fingerprint,
            scenario_id=scenario_id,
            network_mode=network_mode,
        )
        if existing is not None:
            raise DuplicateRunError(
                f"indicator_result_set already exists for slug={indicator_slug!r} "
                f"fingerprint={input_fingerprint!r} scenario={scenario_id} "
                f"mode={network_mode}",
                context={
                    "indicator_slug": indicator_slug,
                    "input_fingerprint": input_fingerprint,
                    "scenario_id": str(scenario_id) if scenario_id else None,
                    "network_mode": network_mode,
                    "existing_id": str(existing.id),
                },
            )

        new_row = IndicatorResultSetRow(
            id=IndicatorResultSetId(uuid4()),
            indicator_slug=indicator_slug,
            task_id=task_id,
            scenario_id=scenario_id,
            network_mode=network_mode,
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

        # Application-layer FK validation for feature_id (parity with the DuckDB
        # adapter; SQL FK was dropped in migration 0006). Unconditional when
        # there are rows — a missing feature handle is a wiring bug, not a reason
        # to silently skip validation and diverge from DuckDB.
        if materialized:
            if self._features is None:
                raise PreconditionFailedError(
                    "indicator-result repository has no feature handle bound "
                    "(features=); cannot validate feature_id references."
                )
            distinct_fids = {r.feature_id for r in materialized}
            missing = distinct_fids - self._features.existing_ids(distinct_fids)
            if missing:
                raise unknown_feature_ids_error("indicator_result", missing)

        self._rows[result_set_id].extend(materialized)
        return len(materialized)

    def write_results_and_complete(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
        *,
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        if result_set_id not in self._sets:
            raise NotFoundError(str(result_set_id))
        materialized = list(rows)

        if materialized:
            if self._features is None:
                raise PreconditionFailedError(
                    "indicator-result repository has no feature handle bound "
                    "(features=); cannot validate feature_id references."
                )
            distinct_fids = {r.feature_id for r in materialized}
            missing = distinct_fids - self._features.existing_ids(distinct_fids)
            if missing:
                raise unknown_feature_ids_error("indicator_result", missing)

        self._rows[result_set_id].extend(materialized)
        return self.complete_result_set(
            result_set_id,
            status="succeeded",
            completed_at=completed_at,
            lineage_json=lineage_json,
        )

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
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        for r in self._sets.values():
            if (
                r.indicator_slug == indicator_slug
                and r.input_fingerprint == input_fingerprint
                and r.scenario_id == scenario_id
                and r.network_mode == network_mode
                and r.status in ("running", "succeeded")
            ):
                return r
        return None

    def find_current_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        candidates = [
            r
            for r in self._sets.values()
            if r.indicator_slug == indicator_slug
            and r.scenario_id == scenario_id
            and r.network_mode == network_mode
            and r.status == "succeeded"
        ]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda r: r.completed_at or datetime.min.replace(tzinfo=UTC),
        )

    def current_succeeded_sets_by_slug(
        self,
        *,
        network_mode: str,
        scenario_id: ScenarioId | None = None,
    ) -> dict[str, IndicatorResultSetRow]:
        current: dict[str, IndicatorResultSetRow] = {}
        for r in self._sets.values():
            if (
                r.scenario_id != scenario_id
                or r.network_mode != network_mode
                or r.status != "succeeded"
            ):
                continue
            prev = current.get(r.indicator_slug)
            # Keep the latest by completed_at (mirrors the serving view's dedup).
            if prev is None or (r.completed_at or datetime.min.replace(tzinfo=UTC)) >= (
                prev.completed_at or datetime.min.replace(tzinfo=UTC)
            ):
                current[r.indicator_slug] = r
        return current

    def reconcile_orphaned(self) -> int:
        now = datetime.now(UTC)
        count = 0
        for rsid, row in list(self._sets.items()):
            if row.status == "running":
                self._sets[rsid] = row.model_copy(
                    update={
                        "status": "failed",
                        "completed_at": now,
                        "lineage_json": {"reason": "orphaned"},
                    }
                )
                count += 1
        return count

    def delete_all(self) -> int:
        count = len(self._sets)
        self._sets.clear()
        self._rows.clear()
        return count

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

    def list_values_for_set(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        include_nulls: bool = False,
    ) -> dict[Any, float | None]:
        rows = self._rows.get(result_set_id, [])
        # ``include_nulls`` mirrors ObservationRepository.list_current_values:
        # default drops NULL value_numeric; legacy consumers need the NULL
        # feature_ids to detect an all-null upstream column.
        return {
            r.feature_id: (
                float(r.value_numeric) if r.value_numeric is not None else None
            )
            for r in rows
            if include_nulls or r.value_numeric is not None
        }

    def aggregate_by_parent(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        parent_type_slug: str,
        relationship_kind: str = "spatial_containment",
        agg: str = "mean",
        scenario_id: ScenarioId | None = None,
    ) -> dict[Any, float]:
        """Parity impl of the SQL-pushdown aggregation. Walks the
        in-memory row dict by hand; the DuckDB version pushes the
        equivalent join + GROUP BY into the engine."""
        if agg != "mean":
            raise PreconditionFailedError(
                f"aggregate_by_parent: agg={agg!r} not implemented; "
                "v1 supports 'mean' only"
            )
        if scenario_id is not None:
            raise PreconditionFailedError(
                "aggregate_by_parent: scenario_id != None not supported in v1"
            )
        if result_set_id not in self._sets:
            raise NotFoundError(str(result_set_id))
        if self._features is None or self._relationships is None:
            raise PreconditionFailedError(
                "aggregate_by_parent requires the indicator-result repo "
                "to be wired with feature + relationship handles; check "
                "InMemoryBackend construction."
            )

        # Build child→parent map of current relationships of the kind,
        # filtered to parents of the requested type_slug.
        # ``child_type_slug`` is required by the contract but ignored
        # by both backends (see ``feature_relationship``); pass empty
        # to satisfy the signature.
        relationships = self._relationships.list_relationships_by_kind(
            relationship_kind=relationship_kind,
            child_type_slug="",
            scenario_id=None,
        )
        valid_parent_ids = {
            f.id
            for f in self._features.list_current_features(
                feature_type_slug=parent_type_slug
            )
        }
        parent_by_child = {
            r.child_feature_id: r.parent_feature_id
            for r in relationships
            if r.parent_feature_id in valid_parent_ids
        }

        # Sum and count per parent over the result_set's rows.
        sums: dict[Any, float] = {}
        counts: dict[Any, int] = {}
        import math as _math

        for row in self._rows[result_set_id]:
            v = row.value_numeric
            if v is None or not _math.isfinite(v):
                continue
            parent = parent_by_child.get(row.feature_id)
            if parent is None:
                continue
            sums[parent] = sums.get(parent, 0.0) + float(v)
            counts[parent] = counts.get(parent, 0) + 1
        return {p: sums[p] / counts[p] for p in sums}

    def aggregate_weighted_by_parent(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        parent_type_slug: str,
        weight_attribute_key: str,
        weight_feature_type_slug: str,
        relationship_kind: str = "spatial_containment",
        scenario_id: ScenarioId | None = None,
    ) -> dict[Any, float]:
        """Memory parity for ``aggregate_weighted_by_parent``."""
        import math as _math

        from ghsci.storage.errors import PreconditionFailedError

        if scenario_id is not None:
            raise PreconditionFailedError(
                "aggregate_weighted_by_parent: scenario_id != None not supported in v1"
            )
        if result_set_id not in self._sets:
            raise NotFoundError(str(result_set_id))
        # Wiring precondition: MemoryProjectBackend binds the feature,
        # relationship, and observation repos onto this repo at
        # construction. Fail loud if any is missing rather than
        # AttributeError-ing deep in the aggregation below.
        obs_repo = getattr(self, "_observation_repo", None)
        if self._features is None or self._relationships is None or obs_repo is None:
            raise PreconditionFailedError(
                "aggregate_weighted_by_parent requires the indicator-result "
                "repo to be wired with feature, relationship, and observation "
                "repo handles; check InMemoryBackend construction."
            )

        # Resolve parents.
        valid_parent_ids = {
            f.id
            for f in self._features.list_current_features(
                feature_type_slug=parent_type_slug
            )
        }
        relationships = self._relationships.list_relationships_by_kind(
            relationship_kind=relationship_kind,
            child_type_slug="",
            scenario_id=None,
        )
        parent_by_child = {
            r.child_feature_id: r.parent_feature_id
            for r in relationships
            if r.parent_feature_id in valid_parent_ids
        }

        # Fetch weight observations (filtered to current) via the bound
        # observation repo (checked in the wiring precondition above).
        weights: dict[Any, float] = {}
        for o in obs_repo.list_current_observations(
            attribute_key=weight_attribute_key,
            feature_type_slug=weight_feature_type_slug,
        ):
            v = o.value_numeric
            if v is None:
                continue
            weights[o.feature_id] = float(v)

        # Accumulate Σ(value × weight) and Σ(weight) per parent.
        wsum: dict[Any, float] = {}
        weight_total: dict[Any, float] = {}
        for row in self._rows[result_set_id]:
            v = row.value_numeric
            if v is None or not _math.isfinite(v):
                continue
            parent = parent_by_child.get(row.feature_id)
            if parent is None:
                continue
            w = weights.get(row.feature_id)
            if w is None:
                continue
            if not _math.isfinite(w) or w < 0:
                raise PreconditionFailedError(
                    "aggregate_weighted_by_parent: population weights must be "
                    f"finite and non-negative, got {w!r}"
                )
            if w == 0.0:
                continue
            wsum[parent] = wsum.get(parent, 0.0) + float(v) * w
            weight_total[parent] = weight_total.get(parent, 0.0) + w
        return {p: wsum[p] / weight_total[p] for p in wsum if weight_total[p] != 0}


__all__ = ["InMemoryIndicatorResultRepository"]
