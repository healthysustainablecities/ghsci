"""Postgres ``PhaseOutputMarkerRepository``.

The project side of cross-database publication (ADR 0003 D12).

`committed_at` is written by the database default rather than by the caller: the
marker records when THIS database durably accepted the output, and a timestamp
passed in from the control plane would describe a different clock and a
different commit.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.phase_output_marker import PhaseOutputMarker
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "phase_output_id, workflow_run_id, phase_run_id, phase_key, "
    "input_fingerprint, scenario_id, scenario_key, generation, "
    "semantic_fingerprint, upstream_output_ids_json, artifact_manifest_json, "
    "validation_result_json, invalidates_json, committed_at"
)


def _marker(d: dict[str, Any]) -> PhaseOutputMarker:
    return PhaseOutputMarker(
        phase_output_id=str(d["phase_output_id"]),
        workflow_run_id=str(d["workflow_run_id"]),
        phase_run_id=str(d["phase_run_id"]),
        phase_key=d["phase_key"],
        input_fingerprint=d["input_fingerprint"],
        scenario_id=str(d["scenario_id"]) if d["scenario_id"] else None,
        scenario_key=d["scenario_key"],
        generation=int(d["generation"]) if d["generation"] is not None else None,
        semantic_fingerprint=d["semantic_fingerprint"],
        upstream_output_ids_json=list(json_or(d["upstream_output_ids_json"], [])),
        artifact_manifest_json=json_or(d["artifact_manifest_json"], {}),
        validation_result_json=d["validation_result_json"],
        invalidates_json=list(json_or(d["invalidates_json"], [])),
        committed_at=d["committed_at"],
    )


class PostgresPhaseOutputMarkerRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    def commit_marker(self, marker: PhaseOutputMarker) -> PhaseOutputMarker:
        """The retry path is the ON CONFLICT clause.

        A publisher that crashed between this commit and the control-plane one
        comes back through here, and the STORED marker — not the one just built
        — is the real record. The baseline gets that with a read inside
        `atomic()`; `DO NOTHING` plus a fallback read gets it without holding a
        write lock across a round trip, and without two publishers racing past
        one read.
        """
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "INSERT INTO phase_output_marker (phase_output_id, project_id, "
                "workflow_run_id, phase_run_id, phase_key, input_fingerprint, "
                "scenario_id, scenario_key, generation, semantic_fingerprint, "
                "upstream_output_ids_json, artifact_manifest_json, "
                "validation_result_json, invalidates_json) VALUES (%s, %s, %s, "
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (phase_run_id) DO NOTHING "
                f"RETURNING {_COLUMNS}",
                (
                    marker.phase_output_id,
                    self._project_id,
                    marker.workflow_run_id,
                    marker.phase_run_id,
                    marker.phase_key,
                    marker.input_fingerprint,
                    marker.scenario_id,
                    marker.scenario_key,
                    marker.generation,
                    marker.semantic_fingerprint,
                    Jsonb(marker.upstream_output_ids_json),
                    Jsonb(marker.artifact_manifest_json),
                    (
                        None
                        if marker.validation_result_json is None
                        else Jsonb(marker.validation_result_json)
                    ),
                    Jsonb(marker.invalidates_json),
                ),
            )
            inserted = cur.fetchone()
            if inserted is not None:
                return _marker(inserted)
        stored = self.get_marker(marker.phase_run_id)
        if stored is None:  # pragma: no cover - ON CONFLICT fired, so it exists
            raise RuntimeError("phase output marker vanished after insert")
        return stored

    def get_marker(self, phase_run_id: str) -> PhaseOutputMarker | None:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM phase_output_marker "
                "WHERE project_id = %s AND phase_run_id = %s",
                (self._project_id, phase_run_id),
            )
            row = cur.fetchone()
        return None if row is None else _marker(row)

    def list_markers_for_workflow(
        self, workflow_run_id: str
    ) -> list[PhaseOutputMarker]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM phase_output_marker "
                "WHERE project_id = %s AND workflow_run_id = %s "
                "ORDER BY committed_at",
                (self._project_id, workflow_run_id),
            )
            return [_marker(r) for r in cur.fetchall()]


__all__ = ["PostgresPhaseOutputMarkerRepository"]
