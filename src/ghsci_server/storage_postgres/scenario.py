"""Postgres ``ScenarioRepository`` — ``scenario`` + ``scenario_delta``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from ghsci.storage.errors import (
    CycleDetectedError,
    NotFoundError,
    PreconditionFailedError,
    ScenarioImmutabilityError,
    scenario_name_conflict,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IngestionRunId,
    ProjectId,
    ScenarioDeltaId,
    ScenarioId,
    new_row_id,
)
from ghsci.storage.interfaces.scenario import (
    SCENARIO_CHAIN_MAX_DEPTH,
    Scenario,
    ScenarioDelta,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or
from ghsci_server.storage_postgres.input_generation import (
    bump_generations,
    scenario_term,
)

_SCENARIO_COLUMNS = (
    "id, project_id, name, description, parent_scenario_id, "
    "config_snapshot_id, created_by, created_at"
)
_DELTA_COLUMNS = (
    "id, scenario_id, delta_kind, target_feature_type_slug, target_feature_id, "
    "target_attribute_key, payload_json, derived_from_ingestion_run_id, created_at"
)


def _scenario(d: dict[str, Any]) -> Scenario:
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
        created_at=d["created_at"],
    )


def _delta(d: dict[str, Any]) -> ScenarioDelta:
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
        payload_json=json_or(d["payload_json"], {}),
        derived_from_ingestion_run_id=(
            IngestionRunId(d["derived_from_ingestion_run_id"])
            if d["derived_from_ingestion_run_id"] is not None
            else None
        ),
        created_at=d["created_at"],
    )


class PostgresScenarioRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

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
        scenario_id = ScenarioId(new_row_id())
        with self._connections.connection() as conn, conn.transaction():
            if parent_scenario_id is not None:
                if not self._exists(conn, parent_scenario_id):
                    raise NotFoundError(str(parent_scenario_id))
                chain = self._chain(conn, parent_scenario_id)
                if len(chain) + 1 > SCENARIO_CHAIN_MAX_DEPTH:
                    raise PreconditionFailedError(
                        f"scenario chain depth would exceed "
                        f"SCENARIO_CHAIN_MAX_DEPTH={SCENARIO_CHAIN_MAX_DEPTH}",
                        context={
                            "parent_scenario_id": str(parent_scenario_id),
                            "chain_len": len(chain),
                        },
                    )
            try:
                conn.execute(
                    "INSERT INTO scenario (id, project_id, name, description, "
                    "parent_scenario_id, config_snapshot_id, created_by, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        scenario_id,
                        project_id,
                        name,
                        description,
                        parent_scenario_id,
                        config_snapshot_id,
                        created_by,
                        datetime.now(UTC),
                    ),
                )
            except UniqueViolation as exc:
                # The baseline front-loads a name-clash SELECT so a duplicate is
                # a typed 409 rather than a raw constraint 500. Same typed error,
                # arrived at from the index instead — which also closes the gap
                # the read leaves between checking and inserting.
                raise scenario_name_conflict(str(project_id), name) from exc
        return scenario_id

    def get_scenario(self, scenario_id: ScenarioId) -> Scenario:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SCENARIO_COLUMNS} FROM scenario "
                "WHERE project_id = %s AND id = %s",
                (self._project_id, scenario_id),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(str(scenario_id))
        return _scenario(row)

    def list_scenarios(self, project_id: ProjectId) -> list[Scenario]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_SCENARIO_COLUMNS} FROM scenario WHERE project_id = %s "
                "ORDER BY created_at DESC, id",
                (project_id,),
            )
            return [_scenario(r) for r in cur.fetchall()]

    def add_delta(self, scenario_id: ScenarioId, delta: ScenarioDelta) -> None:
        self.add_deltas(scenario_id, [delta])

    def add_deltas(
        self, scenario_id: ScenarioId, deltas: Sequence[ScenarioDelta]
    ) -> None:
        """Append deltas as ONE unit: all of them land, or none of them do.

        Some deltas are only meaningful together — a scenario-added `grid_cell`
        and the containment edge that puts it in the region are one change, and a
        cell without its edge is invisible to every regional aggregate.

        The checks run INSIDE the transaction that does the inserts, where the
        baseline runs them before opening one. On a single-writer engine that
        gap cannot be observed; here it can, so an `indicator_result_set` landing
        between the immutability check and the append would otherwise slip past.
        """
        if not deltas:
            return
        with self._connections.connection() as conn, conn.transaction():
            if not self._exists(conn, scenario_id):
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
            locked = conn.execute(
                "SELECT 1 FROM indicator_result_set "
                "WHERE project_id = %s AND scenario_id = %s LIMIT 1",
                (self._project_id, scenario_id),
            ).fetchone()
            if locked is not None:
                raise ScenarioImmutabilityError(
                    f"scenario {scenario_id} already referenced by an "
                    f"indicator_result_set; deltas are immutable",
                    context={"scenario_id": str(scenario_id)},
                )
            conn.cursor().executemany(
                f"INSERT INTO scenario_delta (project_id, {_DELTA_COLUMNS}) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        self._project_id,
                        d.id,
                        d.scenario_id,
                        d.delta_kind,
                        d.target_feature_type_slug,
                        d.target_feature_id,
                        d.target_attribute_key,
                        Jsonb(d.payload_json or {}),
                        d.derived_from_ingestion_run_id,
                        d.created_at,
                    )
                    for d in deltas
                ],
            )
            bump_generations(conn, self._project_id, [scenario_term(scenario_id)])

    def list_deltas(self, scenario_id: ScenarioId) -> list[ScenarioDelta]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            if not self._exists(conn, scenario_id):
                raise NotFoundError(str(scenario_id))
            cur.execute(
                f"SELECT {_DELTA_COLUMNS} FROM scenario_delta "
                "WHERE project_id = %s AND scenario_id = %s "
                "ORDER BY created_at, id",
                (self._project_id, scenario_id),
            )
            return [_delta(r) for r in cur.fetchall()]

    def resolve_ancestor_chain(self, scenario_id: ScenarioId) -> list[ScenarioId]:
        with self._connections.connection() as conn:
            if not self._exists(conn, scenario_id):
                raise NotFoundError(str(scenario_id))
            return self._chain(conn, scenario_id)

    # -- internals ---------------------------------------------------

    def _exists(self, conn: Any, scenario_id: ScenarioId) -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM scenario WHERE project_id = %s AND id = %s",
                (self._project_id, scenario_id),
            ).fetchone()
            is not None
        )

    def _chain(self, conn: Any, scenario_id: ScenarioId) -> list[ScenarioId]:
        """The scenario and its ancestors, nearest first.

        One recursive CTE where the baseline issues a query per level, because
        it has to: a chain of five is five round trips there and one here. The
        depth cap is applied by fetching one MORE row than the cap allows, so
        exceeding it is still detected rather than silently truncated.

        Cycles cannot appear — creation rejects them — but the guard stays,
        because a cycle would make this query run to the LIMIT rather than
        terminate, and reporting that as a chain of five would be worse than
        raising. `visited` carries the path so the check is per-branch.
        """
        rows = conn.execute(
            """
            WITH RECURSIVE ancestors(id, parent_scenario_id, depth, visited) AS (
                SELECT s.id, s.parent_scenario_id, 1, ARRAY[s.id]
                FROM scenario s
                WHERE s.project_id = %s AND s.id = %s
              UNION ALL
                SELECT s.id, s.parent_scenario_id, a.depth + 1, a.visited || s.id
                FROM scenario s
                JOIN ancestors a ON s.id = a.parent_scenario_id
                WHERE s.project_id = %s
                  AND NOT s.id = ANY(a.visited)
                  AND a.depth <= %s
            )
            SELECT id, depth FROM ancestors ORDER BY depth
            """,
            (
                self._project_id,
                scenario_id,
                self._project_id,
                SCENARIO_CHAIN_MAX_DEPTH,
            ),
        ).fetchall()
        if rows and rows[-1][1] > SCENARIO_CHAIN_MAX_DEPTH:
            raise PreconditionFailedError(
                f"scenario chain depth exceeds "
                f"SCENARIO_CHAIN_MAX_DEPTH={SCENARIO_CHAIN_MAX_DEPTH}",
                context={"scenario_id": str(scenario_id)},
            )
        chain = [ScenarioId(r[0]) for r in rows]
        if len(chain) != len(set(chain)):  # pragma: no cover - creation rejects
            raise CycleDetectedError(
                "scenario parent chain forms a cycle",
                context={"scenario_id": str(scenario_id)},
            )
        return chain


__all__ = ["PostgresScenarioRepository"]
