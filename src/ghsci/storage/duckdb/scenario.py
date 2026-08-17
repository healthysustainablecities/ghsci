"""DuckDB-backed ``ScenarioRepository``.

The immutability check queries ``curated.indicator_result_set`` directly
(slice 7 landed the IndicatorResultRepository that creates those rows).

Cross-DB references (``project_id``, ``config_snapshot_id``) are
application-level, not enforced at the DB layer.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.duckdb._shared import (
    coerce_json,
    fetch_all_dicts,
    fetch_one_dict,
)
from ghsci.storage.duckdb.input_generation import bump_generations, scenario_term
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import (
    CycleDetectedError,
    NotFoundError,
    PreconditionFailedError,
    ScenarioImmutabilityError,
    scenario_name_conflict,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    ProjectId,
    ScenarioDeltaId,
    ScenarioId,
)
from ghsci.storage.interfaces.scenario import (
    SCENARIO_CHAIN_MAX_DEPTH,
    Scenario,
    ScenarioDelta,
)

_SCENARIO_COLUMNS = (
    "id, project_id, name, description, parent_scenario_id, "
    "config_snapshot_id, created_by, created_at"
)

_DELTA_COLUMNS = (
    "id, scenario_id, delta_kind, target_feature_type_slug, "
    "target_feature_id, target_attribute_key, payload_json, "
    "derived_from_ingestion_run_id, created_at"
)


def _scenario_from_dict(d: dict[str, Any]) -> Scenario:
    return Scenario(
        id=ScenarioId(d["id"]),
        project_id=ProjectId(d["project_id"]),
        name=d["name"],
        description=d["description"],
        parent_scenario_id=(
            ScenarioId(d["parent_scenario_id"])
            if d["parent_scenario_id"] is not None
            else None
        ),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        created_by=d["created_by"],
        created_at=_aware(d["created_at"]),
    )


def _delta_from_dict(d: dict[str, Any]) -> ScenarioDelta:
    from ghsci.storage.ids import FeatureId, IngestionRunId

    return ScenarioDelta(
        id=ScenarioDeltaId(d["id"]),
        scenario_id=ScenarioId(d["scenario_id"]),
        delta_kind=d["delta_kind"],
        target_feature_type_slug=d["target_feature_type_slug"],
        target_feature_id=(
            FeatureId(d["target_feature_id"])
            if d["target_feature_id"] is not None
            else None
        ),
        target_attribute_key=d["target_attribute_key"],
        payload_json=(coerce_json(d["payload_json"]) or {}),
        derived_from_ingestion_run_id=(
            IngestionRunId(d["derived_from_ingestion_run_id"])
            if d["derived_from_ingestion_run_id"] is not None
            else None
        ),
        created_at=_aware(d["created_at"]),
    )


class DuckdbScenarioRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def create_scenario(
        self,
        *,
        project_id: ProjectId,
        name: str,
        description: str | None = None,
        parent_scenario_id: ScenarioId | None = None,
        config_snapshot_id: ConfigSnapshotId,
        created_by: str | None = None,
    ) -> ScenarioId:
        # All checks + the insert run inside one ``atomic()`` block so the
        # name-uniqueness / parent / depth read-checks and the insert are a
        # single critical section (no check-then-insert race across concurrent
        # creates) under the process-wide serialization lock.
        with atomic(self._con):
            if parent_scenario_id is not None:
                parent_row = self._con.execute(
                    "SELECT 1 FROM catalog.scenario WHERE id = ?",
                    [str(parent_scenario_id)],
                ).fetchone()
                if parent_row is None:
                    raise NotFoundError(str(parent_scenario_id))
                chain = self.resolve_ancestor_chain(parent_scenario_id)
                if len(chain) + 1 > SCENARIO_CHAIN_MAX_DEPTH:
                    raise PreconditionFailedError(
                        f"scenario chain depth would exceed "
                        f"SCENARIO_CHAIN_MAX_DEPTH={SCENARIO_CHAIN_MAX_DEPTH}",
                        context={
                            "parent_scenario_id": str(parent_scenario_id),
                            "chain_len": len(chain),
                        },
                    )

            # Front-load the ``ux_scenario_project_name`` UNIQUE so a
            # duplicate name is a typed 409 rather than a raw ConstraintException
            # 500 (mirrors ``codename_conflict``, the same typed-409 pattern).
            name_clash = self._con.execute(
                "SELECT 1 FROM catalog.scenario "
                "WHERE project_id = ? AND name = ? LIMIT 1",
                [str(project_id), name],
            ).fetchone()
            if name_clash is not None:
                raise scenario_name_conflict(str(project_id), name)

            scenario_id = ScenarioId(uuid4())
            now = datetime.now(UTC)
            self._con.execute(
                "INSERT INTO catalog.scenario "
                "(id, project_id, name, description, parent_scenario_id, "
                " config_snapshot_id, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    str(scenario_id),
                    str(project_id),
                    name,
                    description,
                    str(parent_scenario_id) if parent_scenario_id is not None else None,
                    str(config_snapshot_id),
                    created_by,
                    now,
                ],
            )
        return scenario_id

    def get_scenario(self, scenario_id: ScenarioId) -> Scenario:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_SCENARIO_COLUMNS} FROM catalog.scenario WHERE id = ?",
                [str(scenario_id)],
            )
        )
        if row is None:
            raise NotFoundError(str(scenario_id))
        return _scenario_from_dict(row)

    def list_scenarios(self, project_id: ProjectId) -> list[Scenario]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_SCENARIO_COLUMNS} FROM catalog.scenario "
                "WHERE project_id = ? ORDER BY created_at DESC, id",
                [str(project_id)],
            )
        )
        return [_scenario_from_dict(r) for r in rows]

    def add_delta(
        self,
        scenario_id: ScenarioId,
        delta: ScenarioDelta,
    ) -> None:
        self.add_deltas(scenario_id, [delta])

    def add_deltas(
        self,
        scenario_id: ScenarioId,
        deltas: Sequence[ScenarioDelta],
    ) -> None:
        """Append deltas as ONE unit: all of them land, or none of them do.

        Some deltas are only meaningful together. A scenario-added ``grid_cell`` and
        the ``spatial_containment`` edge that puts it in the region are one change: a
        cell without its edge is invisible to every regional aggregate, so a
        half-written pair is not a smaller version of the change, it is a different and
        wrong one. Appending them through two separate calls left exactly that state
        behind whenever the second write failed.
        """
        if not deltas:
            return
        existing = self._con.execute(
            "SELECT 1 FROM catalog.scenario WHERE id = ?",
            [str(scenario_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(scenario_id))
        for delta in deltas:
            if delta.scenario_id != scenario_id:
                raise PreconditionFailedError(
                    "delta.scenario_id does not match the scenario_id argument",
                    context={
                        "expected": str(scenario_id),
                        "actual": str(delta.scenario_id),
                    },
                )
        # Immutability: any indicator_result_set referencing this
        # scenario locks future delta appends.
        locked = self._con.execute(
            "SELECT 1 FROM curated.indicator_result_set WHERE scenario_id = ? LIMIT 1",
            [str(scenario_id)],
        ).fetchone()
        if locked is not None:
            raise ScenarioImmutabilityError(
                f"scenario {scenario_id} already referenced by an "
                f"indicator_result_set; deltas are immutable",
                context={"scenario_id": str(scenario_id)},
            )

        with atomic(self._con):
            for delta in deltas:
                self._con.execute(
                    f"INSERT INTO curated.scenario_delta ({_DELTA_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        str(delta.id),
                        str(delta.scenario_id),
                        delta.delta_kind,
                        delta.target_feature_type_slug,
                        str(delta.target_feature_id)
                        if delta.target_feature_id is not None
                        else None,
                        delta.target_attribute_key,
                        json.dumps(delta.payload_json or {}),
                        str(delta.derived_from_ingestion_run_id)
                        if delta.derived_from_ingestion_run_id is not None
                        else None,
                        delta.created_at,
                    ],
                )
            bump_generations(self._con, [scenario_term(scenario_id)])

    def list_deltas(self, scenario_id: ScenarioId) -> list[ScenarioDelta]:
        existing = self._con.execute(
            "SELECT 1 FROM catalog.scenario WHERE id = ?",
            [str(scenario_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(scenario_id))
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_DELTA_COLUMNS} FROM curated.scenario_delta "
                "WHERE scenario_id = ? ORDER BY created_at, id",
                [str(scenario_id)],
            )
        )
        return [_delta_from_dict(r) for r in rows]

    def resolve_ancestor_chain(self, scenario_id: ScenarioId) -> list[ScenarioId]:
        existing = self._con.execute(
            "SELECT 1 FROM catalog.scenario WHERE id = ?",
            [str(scenario_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(scenario_id))

        chain: list[ScenarioId] = []
        seen: set[ScenarioId] = set()
        current: ScenarioId | None = scenario_id
        while current is not None:
            if current in seen:
                raise CycleDetectedError(
                    "scenario parent chain forms a cycle",
                    context={"scenario_id": str(current)},
                )
            seen.add(current)
            chain.append(current)
            if len(chain) > SCENARIO_CHAIN_MAX_DEPTH:
                raise PreconditionFailedError(
                    f"scenario chain depth exceeds "
                    f"SCENARIO_CHAIN_MAX_DEPTH={SCENARIO_CHAIN_MAX_DEPTH}",
                    context={"scenario_id": str(scenario_id)},
                )
            row = self._con.execute(
                "SELECT parent_scenario_id FROM catalog.scenario WHERE id = ?",
                [str(current)],
            ).fetchone()
            assert row is not None
            current = ScenarioId(row[0]) if row[0] is not None else None
        return chain


__all__ = ["DuckdbScenarioRepository"]
