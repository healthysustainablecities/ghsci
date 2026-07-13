"""``ScenarioRepository`` — ``catalog.scenario`` + ``curated.scenario_delta``.

Active in v1 per ``14_SCENARIO_ARCHITECTURE.md`` and the operations
list in ``03_STORAGE_ABSTRACTION.md``. CRUD on scenarios; append-only
on deltas; immutability after first ``indicator_result_set``
reference. Bounded ancestor chain (max depth 5).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IngestionRunId,
    ProjectId,
    ScenarioDeltaId,
    ScenarioId,
)

SCENARIO_CHAIN_MAX_DEPTH = 5
"""Hard cap (per 06_CANONICAL_DATA_MODEL.md). v2 may revisit."""

DeltaKind = Literal[
    "feature_add",
    "feature_remove",
    "observation_override",
    "observation_remove",
    "relationship_add",
    "relationship_remove",
]


class Scenario(BaseModel):
    """One row from ``catalog.scenario``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ScenarioId
    project_id: ProjectId
    name: str
    description: str | None = None
    parent_scenario_id: ScenarioId | None = None
    config_snapshot_id: ConfigSnapshotId
    created_by: str | None = None
    created_at: datetime


class ScenarioDelta(BaseModel):
    """One row from ``curated.scenario_delta`` (append-only per scenario)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ScenarioDeltaId
    scenario_id: ScenarioId
    delta_kind: DeltaKind
    target_feature_type_slug: str | None = None
    target_feature_id: FeatureId | None = None
    target_attribute_key: str | None = None
    payload_json: dict[str, Any] = {}
    derived_from_ingestion_run_id: IngestionRunId | None = None
    created_at: datetime


class ScenarioRepository(Protocol):
    """CRUD on scenarios + append-only on deltas.

    ``project_id`` is taken explicitly on ``create_scenario`` and
    ``list_scenarios`` per ``03_STORAGE_ABSTRACTION.md`` — scenarios
    cross the per-project / global boundary because they reference
    ``project_config_snapshot.id`` from the global DB.
    """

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
        """Create a new scenario row and return its id.

        Cycle attempts (resolving the parent chain hits the new id)
        raise ``CycleDetectedError``. Chain depth > 5 is rejected as
        ``PreconditionFailedError``.
        """

    def get_scenario(self, scenario_id: ScenarioId) -> Scenario:
        """Single-row fetch. Raises ``NotFoundError``."""

    def list_scenarios(self, project_id: ProjectId) -> list[Scenario]:
        """All scenarios in one project, newest-first."""

    def add_delta(
        self,
        scenario_id: ScenarioId,
        delta: ScenarioDelta,
    ) -> None:
        """Append one delta. Rejects if any ``indicator_result_set`` already
        references the scenario (raises ``ScenarioImmutabilityError``)."""

    def add_deltas(
        self,
        scenario_id: ScenarioId,
        deltas: Sequence[ScenarioDelta],
    ) -> None:
        """Append several deltas as ONE unit: all of them land, or none of them do.

        Some deltas are only meaningful together — a scenario-added ``grid_cell`` and
        the ``spatial_containment`` edge that puts it in the region are one change, and
        a cell without its edge is invisible to every regional aggregate. Callers with
        such a group MUST use this rather than looping over ``add_delta``, which leaves
        exactly that half-written state behind when a later write fails.

        Same rejections as ``add_delta`` (unknown scenario, mismatched
        ``scenario_id``, ``ScenarioImmutabilityError``), evaluated once for the batch.
        """

    def list_deltas(self, scenario_id: ScenarioId) -> list[ScenarioDelta]:
        """All deltas for a scenario in append order (insertion-stable)."""

    def resolve_ancestor_chain(self, scenario_id: ScenarioId) -> list[ScenarioId]:
        """Walk ``parent_scenario_id`` up to ``SCENARIO_CHAIN_MAX_DEPTH``.

        Used by every scenario-aware repository read to compose the
        delta-application order. Cycles can't appear (rejected at
        creation), but the depth cap is enforced defensively.
        """


__all__ = [
    "DeltaKind",
    "SCENARIO_CHAIN_MAX_DEPTH",
    "Scenario",
    "ScenarioDelta",
    "ScenarioRepository",
]
