"""Tier 3 — ``ScenarioRepository`` contract.

Parametrized over ``[memory, duckdb]``. Architectural invariants per
``14_SCENARIO_ARCHITECTURE.md`` and ``06_CANONICAL_DATA_MODEL.md``:

* Bounded ancestor chain (max depth ``SCENARIO_CHAIN_MAX_DEPTH``).
* Cycle prevention at ``create_scenario``.
* ``add_delta`` rejected once an ``indicator_result_set`` references
  the scenario (``ScenarioImmutabilityError``).
* Cross-DB references (``project_id``, ``config_snapshot_id``) are
  application-level identifiers; not enforced by the DB layer.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import (
    NotFoundError,
    PreconditionFailedError,
    ScenarioImmutabilityError,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    ProjectId,
    ScenarioDeltaId,
    ScenarioId,
)
from ghsci.storage.interfaces.scenario import (
    SCENARIO_CHAIN_MAX_DEPTH,
    ScenarioDelta,
)


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, str]]:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(ProjectId(uuid4())), kind
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(ProjectId(uuid4())), kind
        finally:
            backend.close()


def _create(
    repo: Any,
    *,
    project_id: ProjectId | None = None,
    name: str | None = None,
    parent: ScenarioId | None = None,
) -> ScenarioId:
    return repo.create_scenario(
        project_id=project_id or ProjectId(uuid4()),
        name=name or f"scenario-{uuid4().hex[:8]}",
        parent_scenario_id=parent,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )


def _delta(scenario_id: ScenarioId) -> ScenarioDelta:
    return ScenarioDelta(
        id=ScenarioDeltaId(uuid4()),
        scenario_id=scenario_id,
        delta_kind="feature_add",
        target_feature_type_slug="grid_cell",
        payload_json={"hint": "a"},
        created_at=datetime.now(UTC),
    )


# ---- create / get / list -------------------------------------------------


@pytest.mark.contract
def test_create_round_trips(project_backend: tuple[Any, str]) -> None:
    backend, _ = project_backend
    sid = _create(backend.scenario, name="alpha")
    sc = backend.scenario.get_scenario(sid)
    assert sc.id == sid
    assert sc.name == "alpha"
    assert sc.parent_scenario_id is None


@pytest.mark.contract
def test_get_unknown_raises(project_backend: tuple[Any, str]) -> None:
    backend, _ = project_backend
    with pytest.raises(NotFoundError):
        backend.scenario.get_scenario(ScenarioId(uuid4()))


@pytest.mark.contract
def test_list_scenarios_filters_by_project(
    project_backend: tuple[Any, str],
) -> None:
    backend, _ = project_backend
    p1, p2 = ProjectId(uuid4()), ProjectId(uuid4())
    s1 = _create(backend.scenario, project_id=p1, name="p1-a")
    s2 = _create(backend.scenario, project_id=p1, name="p1-b")
    _create(backend.scenario, project_id=p2, name="p2-a")
    listed = backend.scenario.list_scenarios(p1)
    assert {s.id for s in listed} == {s1, s2}


# ---- ancestor chain + depth + cycle --------------------------------------


@pytest.mark.contract
def test_ancestor_chain_returns_leaf_to_root(
    project_backend: tuple[Any, str],
) -> None:
    backend, _ = project_backend
    p = ProjectId(uuid4())
    a = _create(backend.scenario, project_id=p, name="a")
    b = _create(backend.scenario, project_id=p, name="b", parent=a)
    c = _create(backend.scenario, project_id=p, name="c", parent=b)
    chain = backend.scenario.resolve_ancestor_chain(c)
    assert chain == [c, b, a]


@pytest.mark.contract
def test_chain_depth_cap_rejects_creation(
    project_backend: tuple[Any, str],
) -> None:
    backend, _ = project_backend
    p = ProjectId(uuid4())
    parent: ScenarioId | None = None
    # Build the chain up to the cap (inclusive).
    for i in range(SCENARIO_CHAIN_MAX_DEPTH):
        parent = _create(backend.scenario, project_id=p, name=f"d{i}", parent=parent)
    # Adding one more breaches the cap.
    with pytest.raises(PreconditionFailedError):
        _create(backend.scenario, project_id=p, name="too-deep", parent=parent)


@pytest.mark.contract
def test_unknown_parent_raises(project_backend: tuple[Any, str]) -> None:
    backend, _ = project_backend
    with pytest.raises(NotFoundError):
        _create(
            backend.scenario,
            project_id=ProjectId(uuid4()),
            name="orphan",
            parent=ScenarioId(uuid4()),
        )


# ---- deltas + immutability -----------------------------------------------


@pytest.mark.contract
def test_add_delta_appends_in_order(project_backend: tuple[Any, str]) -> None:
    backend, _ = project_backend
    sid = _create(backend.scenario)
    d1, d2 = _delta(sid), _delta(sid)
    backend.scenario.add_delta(sid, d1)
    backend.scenario.add_delta(sid, d2)
    listed = backend.scenario.list_deltas(sid)
    assert [d.id for d in listed] == [d1.id, d2.id]


@pytest.mark.contract
def test_add_delta_unknown_scenario_raises(
    project_backend: tuple[Any, str],
) -> None:
    backend, _ = project_backend
    sid = ScenarioId(uuid4())
    with pytest.raises(NotFoundError):
        backend.scenario.add_delta(sid, _delta(sid))


@pytest.mark.contract
def test_delta_scenario_id_must_match(
    project_backend: tuple[Any, str],
) -> None:
    backend, _ = project_backend
    sid = _create(backend.scenario)
    other = ScenarioId(uuid4())
    with pytest.raises(PreconditionFailedError):
        backend.scenario.add_delta(sid, _delta(other))


@pytest.mark.contract
def test_immutability_after_indicator_reference(
    project_backend: tuple[Any, str],
) -> None:
    """Once an ``indicator_result_set`` references the scenario, no
    further deltas may be appended.

    For the memory backend we use the ``_mark_referenced`` test hook;
    for DuckDB we insert a minimal indicator_result_set row directly
    (slice 7 will land the IndicatorResultRepository that does this in
    production)."""
    backend, kind = project_backend
    sid = _create(backend.scenario)
    backend.scenario.add_delta(sid, _delta(sid))  # before lock: ok

    if kind == "memory":
        backend.scenario._mark_referenced(sid)  # noqa: SLF001 — test hook
    else:
        # Seed an indicator_definition then a result_set referencing
        # this scenario; FK on indicator_slug requires the def first.
        con = backend.scenario._con  # noqa: SLF001 — test seed
        con.execute(
            "INSERT INTO curated.indicator_definition "
            "(slug, name, version, status, computation_kind, "
            " implementation_ref, result_grain, value_type) "
            "VALUES ('pop_per_sqkm', 'Pop per sqkm', 'v1', 'active', "
            "        'direct', 'ghsci.indicators:pop_per_sqkm', "
            "        'feature', 'numeric')"
        )
        con.execute(
            "INSERT INTO curated.indicator_result_set "
            "(id, indicator_slug, task_id, scenario_id, "
            " config_snapshot_id, parameters_hash, input_fingerprint, "
            " code_version, status) "
            "VALUES (?, 'pop_per_sqkm', ?, ?, ?, 'h', 'fp', 'test', "
            "        'succeeded')",
            [str(uuid4()), str(uuid4()), str(sid), str(uuid4())],
        )

    with pytest.raises(ScenarioImmutabilityError):
        backend.scenario.add_delta(sid, _delta(sid))
