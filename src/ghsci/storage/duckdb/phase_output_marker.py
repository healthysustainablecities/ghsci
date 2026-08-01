"""DuckDB-backed ``PhaseOutputMarkerRepository``.

The project side of cross-database publication (ADR 0003 D12).

``committed_at`` is written by the database default rather than by the caller:
the marker records when *this* database durably accepted the output, and a
timestamp passed in from the control plane would describe a different clock and
a different commit.
"""

from __future__ import annotations

import json
from typing import Any

import duckdb

from ghsci.storage.duckdb._shared import (
    aware,
    coerce_json,
    fetch_all_dicts,
    fetch_one_dict,
)
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.interfaces.phase_output_marker import PhaseOutputMarker

_COLUMNS = (
    "phase_output_id, workflow_run_id, phase_run_id, phase_key, "
    "input_fingerprint, semantic_fingerprint, artifact_manifest_json, committed_at"
)


class DuckdbPhaseOutputMarkerRepository:
    """``catalog.phase_output_marker`` adapter against a project DuckDB."""

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def commit_marker(self, marker: PhaseOutputMarker) -> PhaseOutputMarker:
        with atomic(self._con):
            existing = self.get_marker(marker.phase_run_id)
            if existing is not None:
                # The retry path. A publisher that crashed between this commit
                # and the control-plane one comes back through here, and the
                # stored marker — not the one just built — is the real record.
                return existing
            self._con.execute(
                "INSERT INTO catalog.phase_output_marker ("
                " phase_output_id, workflow_run_id, phase_run_id, phase_key,"
                " input_fingerprint, semantic_fingerprint, artifact_manifest_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    marker.phase_output_id,
                    marker.workflow_run_id,
                    marker.phase_run_id,
                    marker.phase_key,
                    marker.input_fingerprint,
                    marker.semantic_fingerprint,
                    json.dumps(marker.artifact_manifest_json),
                ],
            )
            committed = self.get_marker(marker.phase_run_id)
            if committed is None:  # pragma: no cover - insert just succeeded
                raise RuntimeError("phase output marker vanished after insert")
            return committed

    def get_marker(self, phase_run_id: str) -> PhaseOutputMarker | None:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.phase_output_marker "
                "WHERE phase_run_id = ?",
                [phase_run_id],
            )
        )
        return None if row is None else _to_marker(row)

    def list_markers_for_workflow(
        self, workflow_run_id: str
    ) -> list[PhaseOutputMarker]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.phase_output_marker "
                "WHERE workflow_run_id = ? ORDER BY committed_at",
                [workflow_run_id],
            )
        )
        return [_to_marker(r) for r in rows]


def _to_marker(row: dict[str, Any]) -> PhaseOutputMarker:
    return PhaseOutputMarker(
        phase_output_id=str(row["phase_output_id"]),
        workflow_run_id=str(row["workflow_run_id"]),
        phase_run_id=str(row["phase_run_id"]),
        phase_key=row["phase_key"],
        input_fingerprint=row["input_fingerprint"],
        semantic_fingerprint=row["semantic_fingerprint"],
        artifact_manifest_json=coerce_json(row["artifact_manifest_json"]) or {},
        committed_at=aware(row["committed_at"]),
    )


__all__ = ["DuckdbPhaseOutputMarkerRepository"]
