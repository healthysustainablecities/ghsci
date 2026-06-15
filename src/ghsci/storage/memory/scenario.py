"""In-memory ``ScenarioRepository``.

Per ``docs/architecture/14_SCENARIO_ARCHITECTURE.md`` and
``06_CANONICAL_DATA_MODEL.md``:

- Bounded ancestor chain (max depth ``SCENARIO_CHAIN_MAX_DEPTH``).
- Cycle prevention at ``create_scenario``.
- ``add_delta`` is rejected once a scenario has been referenced by an
  ``indicator_result_set`` (``ScenarioImmutabilityError``).

Slice 7 will wire ``IndicatorResultRepository.open_result_set`` to flag
the scenario as referenced; until then the in-memory backend exposes
``_mark_referenced`` so the contract tests can simulate the lock.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from uuid import uuid4

from ghsci.storage.errors import (
    CycleDetectedError,
    NotFoundError,
    PreconditionFailedError,
    ScenarioImmutabilityError,
    scenario_name_conflict,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, ScenarioId
from ghsci.storage.interfaces.scenario import (
    SCENARIO_CHAIN_MAX_DEPTH,
    Scenario,
    ScenarioDelta,
)


class InMemoryScenarioRepository:
    def __init__(self) -> None:
        self._scenarios: dict[ScenarioId, Scenario] = {}
        self._by_project: dict[ProjectId, list[ScenarioId]] = defaultdict(list)
        self._deltas: dict[ScenarioId, list[ScenarioDelta]] = defaultdict(list)
        self._referenced: set[ScenarioId] = set()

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
        if parent_scenario_id is not None:
            if parent_scenario_id not in self._scenarios:
                raise NotFoundError(str(parent_scenario_id))
            # Walking the parent chain establishes the resulting depth.
            chain = self.resolve_ancestor_chain(parent_scenario_id)
            # +1 for the new scenario itself.
            if len(chain) + 1 > SCENARIO_CHAIN_MAX_DEPTH:
                raise PreconditionFailedError(
                    f"scenario chain depth would exceed "
                    f"SCENARIO_CHAIN_MAX_DEPTH={SCENARIO_CHAIN_MAX_DEPTH}",
                    context={
                        "parent_scenario_id": str(parent_scenario_id),
                        "chain_len": len(chain),
                    },
                )

        # Front-load the (project_id, name) uniqueness the DuckDB adapter
        # enforces via ux_scenario_project_name, so both backends raise the
        # same typed 409 on a duplicate-name create (parity).
        if any(
            self._scenarios[i].name == name
            for i in self._by_project.get(project_id, [])
        ):
            raise scenario_name_conflict(str(project_id), name)

        scenario_id = ScenarioId(uuid4())
        # Defensive: a fresh UUID can't collide, but the protocol calls
        # for cycle prevention. parent_scenario_id ∈ existing chain
        # cannot reach scenario_id since the new id isn't in any chain.
        # This branch fires only if a future caller passes a self-id.
        if parent_scenario_id == scenario_id:
            raise CycleDetectedError(
                "scenario parent chain forms a cycle",
                context={"scenario_id": str(scenario_id)},
            )

        scenario = Scenario(
            id=scenario_id,
            project_id=project_id,
            name=name,
            description=description,
            parent_scenario_id=parent_scenario_id,
            config_snapshot_id=config_snapshot_id,
            created_by=created_by,
            created_at=datetime.now(UTC),
        )
        self._scenarios[scenario_id] = scenario
        self._by_project[project_id].append(scenario_id)
        return scenario_id

    def get_scenario(self, scenario_id: ScenarioId) -> Scenario:
        try:
            return self._scenarios[scenario_id]
        except KeyError as exc:
            raise NotFoundError(str(scenario_id)) from exc

    def list_scenarios(self, project_id: ProjectId) -> list[Scenario]:
        ids = self._by_project.get(project_id, [])
        return [self._scenarios[i] for i in reversed(ids)]

    def add_delta(
        self,
        scenario_id: ScenarioId,
        delta: ScenarioDelta,
    ) -> None:
        if scenario_id not in self._scenarios:
            raise NotFoundError(str(scenario_id))
        if scenario_id in self._referenced:
            raise ScenarioImmutabilityError(
                f"scenario {scenario_id} already referenced by an "
                f"indicator_result_set; deltas are immutable",
                context={"scenario_id": str(scenario_id)},
            )
        if delta.scenario_id != scenario_id:
            raise PreconditionFailedError(
                "delta.scenario_id does not match the scenario_id argument",
                context={
                    "expected": str(scenario_id),
                    "actual": str(delta.scenario_id),
                },
            )
        self._deltas[scenario_id].append(delta)

    def list_deltas(self, scenario_id: ScenarioId) -> list[ScenarioDelta]:
        if scenario_id not in self._scenarios:
            raise NotFoundError(str(scenario_id))
        return list(self._deltas.get(scenario_id, []))

    def resolve_ancestor_chain(self, scenario_id: ScenarioId) -> list[ScenarioId]:
        """Walk parent_scenario_id from leaf to root.

        Returns the chain as ``[scenario_id, parent, grandparent, ...]``.
        Cycles cannot exist (rejected at creation), but the depth cap
        is enforced defensively.
        """
        if scenario_id not in self._scenarios:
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
            current = self._scenarios[current].parent_scenario_id
        return chain

    # ---- Wiring hook for IndicatorResultRepository ------------------

    def _mark_referenced(self, scenario_id: ScenarioId) -> None:
        """Flag a scenario as referenced by an indicator_result_set.

        ``InMemoryIndicatorResultRepository.open_result_set`` calls
        this whenever a scenario-tagged result_set is opened, locking
        the scenario against further ``add_delta`` calls (parity with
        the DuckDB adapter, which queries
        ``curated.indicator_result_set`` directly). Contract tests
        also call it to exercise the immutability invariant in
        isolation.
        """
        self._referenced.add(scenario_id)


__all__ = ["InMemoryScenarioRepository"]
