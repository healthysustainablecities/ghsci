"""Tier 4 — instantiating a template across the two tiers.

DuckDB is authoritative, SQLite mirrors it, and there is no transaction
spanning them. What that costs and what protects it is what these assert.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.errors import (
    IdempotencyKeyConflictError,
    MirrorReconciliationError,
    TemplateAlreadyInstantiatedError,
    TemplateChangedError,
    TemplateDeletionInFlightError,
)
from ghsci.api.template_instantiation import (
    TemplateInstantiationService,
    normalize_project_name,
    request_fingerprint,
)
from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.interfaces.deletion import ProjectDeletionOperation
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.templates import PROJECT_TEMPLATES

_TEMPLATE = PROJECT_TEMPLATES[0]
_ALICE = str(uuid.uuid4())
_BOB = str(uuid.uuid4())


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


@pytest.fixture
def backend(deployment: DeploymentConfig) -> Iterator[DuckdbBackend]:
    b = DuckdbBackend(deployment)
    try:
        yield b
    finally:
        b.close()


@pytest.fixture
def control(deployment: DeploymentConfig) -> Iterator[SqliteControlPlane]:
    plane = SqliteControlPlane.for_deployment(deployment)
    try:
        yield plane
    finally:
        plane.close()


@pytest.fixture
def service(
    backend: DuckdbBackend, control: SqliteControlPlane
) -> TemplateInstantiationService:
    return TemplateInstantiationService(backend=backend, control_plane=control)


def _instantiate(
    service: TemplateInstantiationService,
    *,
    owner: str = _ALICE,
    name: str = "My Las Palmas",
    key: str = "key-alice-0001",
    version: str | None = None,
    config_hash: str | None = None,
):
    return service.instantiate(
        _TEMPLATE,
        owner_id=owner,
        project_name=name,
        idempotency_key=key,
        approved_version=version or _TEMPLATE.version,
        approved_hash=config_hash or _TEMPLATE.config_hash,
    )


@pytest.mark.integration
def test_instantiation_creates_an_owned_project_in_both_tiers(
    service: TemplateInstantiationService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
) -> None:
    record = _instantiate(service)

    assert record.owner_id == _ALICE
    assert record.name == "My Las Palmas"
    assert backend.project_config.get_project(record.id).owner_id == _ALICE
    mirrored = control.project_config.find_instantiation(_ALICE, "key-alice-0001")
    assert mirrored is not None
    assert mirrored.record.id == record.id
    assert mirrored.origin.template_id == _TEMPLATE.id
    assert mirrored.origin.template_hash == _TEMPLATE.config_hash


@pytest.mark.integration
def test_the_draft_codename_matches_the_row(
    service: TemplateInstantiationService, backend: DuckdbBackend
) -> None:
    """A row and draft that disagree make the project permanently unrunnable —
    apply compares them and refuses, naming a codename the user never chose."""

    record = _instantiate(service)
    draft = backend.project_config.get_draft(record.id)

    assert draft is not None
    assert draft["codename"] == record.codename
    assert draft["name"] == record.name


@pytest.mark.integration
def test_replaying_the_key_returns_the_same_project(
    service: TemplateInstantiationService, backend: DuckdbBackend
) -> None:
    first = _instantiate(service)
    second = _instantiate(service)

    assert first.id == second.id
    assert len(backend.project_config.list_projects()) == 1


@pytest.mark.integration
def test_reusing_a_key_for_different_work_is_refused(
    service: TemplateInstantiationService,
) -> None:
    """Handing back the original project would tell the caller their NEW
    request succeeded when nothing of the sort happened."""

    _instantiate(service)

    with pytest.raises(IdempotencyKeyConflictError):
        _instantiate(service, name="Something else")


@pytest.mark.integration
def test_a_cosmetic_name_difference_is_still_a_replay(
    service: TemplateInstantiationService,
) -> None:
    first = _instantiate(service, name="My Las Palmas")
    second = _instantiate(service, name="  My   Las  Palmas ")

    assert first.id == second.id
    assert normalize_project_name("  My   Las  Palmas ") == "My Las Palmas"


@pytest.mark.integration
def test_instantiating_against_a_stale_version_or_hash_is_refused(
    service: TemplateInstantiationService,
) -> None:
    """The estimates, settings and preview the client was shown all belong to
    the version they approved."""

    with pytest.raises(TemplateChangedError):
        _instantiate(service, version="999")
    with pytest.raises(TemplateChangedError):
        _instantiate(service, config_hash="deadbeef")


@pytest.mark.integration
def test_two_users_instantiating_one_template_both_get_clean_codenames(
    service: TemplateInstantiationService,
) -> None:
    """The failure that motivated owner-scoped codenames."""

    alice = _instantiate(service, owner=_ALICE, key="key-alice-0001")
    bob = _instantiate(service, owner=_BOB, key="key-bob-0001")

    assert alice.codename == bob.codename == _TEMPLATE.config.codename
    assert not alice.codename.endswith("_2")
    assert not bob.codename.endswith("_2")


@pytest.mark.integration
def test_a_second_copy_is_refused_rather_than_suffixed(
    service: TemplateInstantiationService,
) -> None:
    """This REPLACES "a different key means they want two projects".

    That reading was defensible in the abstract — templates instantiate without
    limit — but the two projects it produced were indistinguishable: identical
    name, identical config, created seconds apart, and a codename differing only
    by a `_2` the user never sees. A project list showing both cannot tell the
    user which is which, so the second copy is not a feature, it is a duplicate.
    """

    _instantiate(service, key="key-alice-0001")
    with pytest.raises(TemplateAlreadyInstantiatedError):
        _instantiate(service, key="key-alice-0002", name="Second go")


@pytest.mark.integration
def test_a_failed_mirror_leaves_the_authoritative_project_and_retries_clean(
    backend: DuckdbBackend, control: SqliteControlPlane, monkeypatch
) -> None:
    """503, not 500: the project EXISTS. Reporting failure would invite the
    caller to create a second one."""

    service = TemplateInstantiationService(backend=backend, control_plane=control)

    def _explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("mirror unavailable")

    monkeypatch.setattr(control.project_config, "create_from_template", _explode)
    with pytest.raises(MirrorReconciliationError):
        _instantiate(service)

    assert len(backend.project_config.list_projects()) == 1

    # The retry finds the authoritative record and repairs the mirror.
    monkeypatch.undo()
    record = _instantiate(service)
    assert len(backend.project_config.list_projects()) == 1
    assert (
        control.project_config.find_instantiation(_ALICE, "key-alice-0001") is not None
    )
    assert record.owner_id == _ALICE


@pytest.mark.integration
def test_one_project_per_template_per_owner(
    service: TemplateInstantiationService,
) -> None:
    """A second copy is indistinguishable from the first — same name, same
    config, same day — so a project list holding both cannot tell them apart,
    and each costs a full analysis run to fill."""

    first = _instantiate(service, key="key-alice-0001")

    with pytest.raises(TemplateAlreadyInstantiatedError) as caught:
        # A DIFFERENT key: this is a genuine second request, not a replay.
        _instantiate(service, key="key-alice-0002", name="Another go")

    # The existing project rides along, so the UI can offer to open it rather
    # than leaving the user at a refusal with nowhere to go.
    assert caught.value.project_id == str(first.id)
    assert caught.value.problem_context() is not None


@pytest.mark.integration
def test_a_replay_still_resolves_after_the_one_per_owner_rule(
    service: TemplateInstantiationService,
) -> None:
    """Order matters: the duplicate check runs AFTER the idempotency lookup.
    Reversed, a client retrying a request whose response was lost would be
    refused by the very project its own first attempt created."""

    first = _instantiate(service, key="key-alice-0001")
    again = _instantiate(service, key="key-alice-0001")
    assert again.id == first.id


@pytest.mark.integration
def test_instantiating_while_the_previous_copy_is_being_deleted_is_refused(
    service: TemplateInstantiationService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
) -> None:
    """The regression: deletion answers 202 and drops the MIRROR row last, so
    for those seconds DuckDB has no project and SQLite still does. Creating then
    committed in DuckDB and blew up on the mirror's (owner_id, codename) index —
    a real project left behind, reported as mirror inconsistency."""

    record = _instantiate(service)
    now = datetime.now(UTC)
    control.project_deletion.start_deletion(
        ProjectDeletionOperation(
            id=str(uuid.uuid4()),
            project_id=str(record.id),
            idempotency_key="delete-alice-template-copy",
            requested_by=_ALICE,
            created_at=now,
            updated_at=now,
        )
    )
    # Exactly the mid-deletion state: authoritative row gone, mirror row intact.
    backend.project_config.delete_project_if_present(record.id)

    with pytest.raises(TemplateDeletionInFlightError):
        _instantiate(service, key="key-alice-0002")


@pytest.mark.integration
def test_an_orphaned_template_mirror_repairs_on_the_next_instantiation(
    service: TemplateInstantiationService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
) -> None:
    """A crash can leave the mirror after the authoritative project is gone.

    With no live deletion operation, "try again in a moment" would be a
    permanent lie. The next request must remove the orphan and create one clean
    project rather than requiring an operator to edit SQLite.
    """

    orphan = _instantiate(service)
    backend.project_config.delete_project_if_present(orphan.id)

    replacement = _instantiate(service, key="key-alice-0002")

    assert replacement.id != orphan.id
    assert [row.id for row in backend.project_config.list_projects()] == [
        replacement.id
    ]
    assert [row.id for row in control.project_config.list_projects()] == [
        replacement.id
    ]


@pytest.mark.integration
def test_factory_reset_purges_the_control_plane_and_allows_a_fresh_copy(
    service: TemplateInstantiationService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    deployment: DeploymentConfig,
) -> None:
    """Regression for the production reset that left a template copy wedged.

    PostgreSQL/DuckDB is authoritative, but the retained SQLite control plane
    still owns uniqueness and deletion ledgers. First-run state therefore means
    both tiers are empty, not merely that the project list looks empty.
    """

    previous = _instantiate(service)
    now = datetime.now(UTC)
    operation = control.project_deletion.start_deletion(
        ProjectDeletionOperation(
            id=str(uuid.uuid4()),
            project_id=str(previous.id),
            idempotency_key="delete-before-reset",
            requested_by=_ALICE,
            created_at=now,
            updated_at=now,
        )
    )
    app = create_app(backend)
    app.state.deployment = deployment
    app.state.control_plane = control

    response = TestClient(app).post(
        "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
    )

    assert response.status_code == 204, response.text
    assert backend.project_config.list_projects() == []
    assert control.project_config.list_projects() == []
    assert control.project_deletion.get_deletion(operation.id) is None

    replacement = _instantiate(service, key="key-alice-after-reset")
    assert replacement.id != previous.id


@pytest.mark.integration
def test_the_fingerprint_covers_everything_the_project_depends_on() -> None:
    base = request_fingerprint(owner_id=_ALICE, template=_TEMPLATE, project_name="Mine")

    assert base == request_fingerprint(
        owner_id=_ALICE, template=_TEMPLATE, project_name="Mine"
    )
    assert base != request_fingerprint(
        owner_id=_BOB, template=_TEMPLATE, project_name="Mine"
    )
    assert base != request_fingerprint(
        owner_id=_ALICE, template=_TEMPLATE, project_name="Other"
    )
    assert base != request_fingerprint(
        owner_id=_ALICE,
        # Derived from the live version, not a literal: a hardcoded "2" silently
        # became a no-op assertion the day the catalog bumped to v2.
        template=_TEMPLATE.model_copy(update={"version": f"{_TEMPLATE.version}-other"}),
        project_name="Mine",
    )
