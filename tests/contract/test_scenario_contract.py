"""Tier 3 — ``ScenarioRepository`` contract.

Runs against DuckDB. Architectural invariants per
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
from tests._support.backends import open_backend, open_project


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _default_project(repo: Any) -> ProjectId:
    """The project the fixture registered, reached from the repository.

    The helper takes a repository rather than the handle, so the handle's
    project id is read off the repository it belongs to.
    """
    return (
        ProjectId(repo._project_id)
        if hasattr(repo, "_project_id")
        else ProjectId(uuid4())
    )


def _pop_per_sqkm_manifest() -> Any:
    """The smallest catalog a result set can reference: indicator_result_set
    has a foreign key on indicator_slug, so the definition must exist first."""
    from ghsci.storage.interfaces.indicator_catalog import (
        CatalogManifest,
        IndicatorDefinitionRow,
    )

    return CatalogManifest(
        definitions=[
            IndicatorDefinitionRow(
                slug="pop_per_sqkm",
                name="Pop per sqkm",
                version="v1",
                status="active",
                computation_kind="direct",
                implementation_ref="ghsci.indicators:pop_per_sqkm",
                result_grain="feature",
                value_type="numeric",
                synced_at=datetime.now(UTC),
            )
        ],
        inputs=[],
        dependencies=[],
        manifest_hash="test-manifest",
    )


def _create(
    repo: Any,
    *,
    project_id: ProjectId | None = None,
    name: str | None = None,
    parent: ScenarioId | None = None,
) -> ScenarioId:
    return repo.create_scenario(
        # A REGISTERED project by default. Under a shared schema (ADR 0008 D1)
        # scenario.project_id is a foreign key, so a bare uuid is not a project.
        project_id=project_id or _default_project(repo),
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
def test_create_round_trips(project_backend: Any) -> None:
    backend = project_backend
    sid = _create(backend.scenario, name="alpha")
    sc = backend.scenario.get_scenario(sid)
    assert sc.id == sid
    assert sc.name == "alpha"
    assert sc.parent_scenario_id is None


@pytest.mark.contract
def test_get_unknown_raises(project_backend: Any) -> None:
    backend = project_backend
    with pytest.raises(NotFoundError):
        backend.scenario.get_scenario(ScenarioId(uuid4()))


@pytest.mark.contract
def test_list_scenarios_filters_by_project(
    project_backend: Any,
) -> None:
    backend = project_backend
    p1 = backend.contract_project_id
    p2 = backend.contract_register_project(ProjectId(uuid4()))
    s1 = _create(backend.scenario, project_id=p1, name="p1-a")
    s2 = _create(backend.scenario, project_id=p1, name="p1-b")
    # The same name in another project is allowed.
    _create(backend.scenario, project_id=p2, name="p1-a")
    listed = backend.scenario.list_scenarios(p1)
    assert {s.id for s in listed} == {s1, s2}


@pytest.mark.contract
def test_duplicate_name_in_project_raises(project_backend: Any) -> None:
    """A typed 409, not the raw UNIQUE ``ConstraintException`` (a 500)."""
    backend = project_backend
    project_id = backend.contract_project_id
    _create(backend.scenario, project_id=project_id, name="baseline")
    with pytest.raises(PreconditionFailedError):
        _create(backend.scenario, project_id=project_id, name="baseline")


# ---- ancestor chain + depth + cycle --------------------------------------


@pytest.mark.contract
def test_ancestor_chain_returns_leaf_to_root(
    project_backend: Any,
) -> None:
    backend = project_backend
    p = backend.contract_project_id
    a = _create(backend.scenario, project_id=p, name="a")
    b = _create(backend.scenario, project_id=p, name="b", parent=a)
    c = _create(backend.scenario, project_id=p, name="c", parent=b)
    chain = backend.scenario.resolve_ancestor_chain(c)
    assert chain == [c, b, a]


@pytest.mark.contract
def test_chain_depth_cap_rejects_creation(
    project_backend: Any,
) -> None:
    backend = project_backend
    p = backend.contract_project_id
    parent: ScenarioId | None = None
    # Build the chain up to the cap (inclusive).
    for i in range(SCENARIO_CHAIN_MAX_DEPTH):
        parent = _create(backend.scenario, project_id=p, name=f"d{i}", parent=parent)
    # Adding one more breaches the cap.
    with pytest.raises(PreconditionFailedError):
        _create(backend.scenario, project_id=p, name="too-deep", parent=parent)


@pytest.mark.contract
def test_unknown_parent_raises(project_backend: Any) -> None:
    backend = project_backend
    with pytest.raises(NotFoundError):
        _create(
            backend.scenario,
            project_id=ProjectId(uuid4()),
            name="orphan",
            parent=ScenarioId(uuid4()),
        )


# ---- deltas + immutability -----------------------------------------------


@pytest.mark.contract
def test_add_delta_appends_in_order(project_backend: Any) -> None:
    backend = project_backend
    sid = _create(backend.scenario)
    d1, d2 = _delta(sid), _delta(sid)
    backend.scenario.add_delta(sid, d1)
    backend.scenario.add_delta(sid, d2)
    listed = backend.scenario.list_deltas(sid)
    assert [d.id for d in listed] == [d1.id, d2.id]


@pytest.mark.contract
def test_add_delta_unknown_scenario_raises(
    project_backend: Any,
) -> None:
    backend = project_backend
    sid = ScenarioId(uuid4())
    with pytest.raises(NotFoundError):
        backend.scenario.add_delta(sid, _delta(sid))


@pytest.mark.contract
def test_delta_scenario_id_must_match(
    project_backend: Any,
) -> None:
    backend = project_backend
    sid = _create(backend.scenario)
    other = ScenarioId(uuid4())
    with pytest.raises(PreconditionFailedError):
        backend.scenario.add_delta(sid, _delta(other))


@pytest.mark.contract
def test_immutability_after_indicator_reference(
    project_backend: Any,
) -> None:
    """Once an ``indicator_result_set`` references the scenario, no
    further deltas may be appended.

    The result set is opened through the repository that owns it. This used to
    seed the two rows with raw SQL through ``backend.scenario._con``, left over
    from before IndicatorResultRepository existed — which pinned DuckDB's
    ``?`` placeholders and its schema-qualified names into a test that is meant
    to be backend-agnostic.
    """
    backend = project_backend
    sid = _create(backend.scenario)
    backend.scenario.add_delta(sid, _delta(sid))  # before lock: ok

    backend.indicator_catalog.sync(_pop_per_sqkm_manifest())
    backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=uuid4(),
        scenario_id=sid,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="test",
    )

    with pytest.raises(ScenarioImmutabilityError):
        backend.scenario.add_delta(sid, _delta(sid))
