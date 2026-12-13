"""Tier 4 — the control plane is the only project store (spec D1), and every
path that creates a project gives the Postgres edition its anchor (D3): the
``projects`` row its foreign keys, partitions and row-level security need,
before the project's first workflow writes data."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api.builtin_examples import ensure_builtin_example
from ghsci.api.template_instantiation import TemplateInstantiationService
from ghsci.storage.ids import ProjectId
from ghsci.templates import PROJECT_TEMPLATES
from tests._support.backends import (
    POSTGRES_DSN_ENV,
    open_backend,
    postgres_anchor,
)
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import app_over

pytestmark = pytest.mark.integration

OWNER = "11111111-1111-4111-8111-111111111111"


def test_every_entry_point_anchors_the_project(tmp_path: Path) -> None:
    with open_backend("postgres", tmp_path / "backend") as backend:
        app = app_over(backend, tmp_path)
        plane = app.state.control_plane
        client = TestClient(app)

        drafted = str(uuid4())
        assert (
            client.put(
                f"/api/v1/projects/{drafted}/draft?create_if_absent=true",
                json={"name": "Drafted", "codename": "drafted"},
            ).status_code
            == 200
        )
        copied = str(uuid4())
        assert (
            client.post(
                f"/api/v1/projects/{drafted}/duplicate",
                json={"project_id": copied, "name": "Copied"},
            ).status_code
            == 201
        )
        # The clone first: it is skipped for an owner who already holds a
        # project under the example's codename, which the template's may be.
        ensure_builtin_example(plane, backend.project_anchor, OWNER)
        # One clone per built-in example.
        cloned = [
            str(p.id)
            for p in plane.project_config.list_projects_for_owner(OWNER)
            if str(p.id) not in {drafted, copied}
        ]
        assert cloned
        template = PROJECT_TEMPLATES[0]
        instantiated = TemplateInstantiationService(
            control_plane=plane, anchor=backend.project_anchor
        ).instantiate(
            template,
            owner_id=OWNER,
            project_name="From a template",
            idempotency_key=str(uuid4()),
            approved_version=template.version,
            approved_hash=template.config_hash,
        )

        for project_id in (drafted, copied, instantiated.id, *cloned):
            assert postgres_anchor(backend, project_id) is not None, project_id
            assert postgres_anchor(backend, project_id)[1], project_id  # type: ignore[index]


def test_the_upload_migration_anchors_the_projects_it_rewrites(
    tmp_path: Path,
) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci.auth.migrate_uploads import migrate
    from ghsci.editions import load_edition_overlay
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.manager import StorageManager

    load_edition_overlay("server")
    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    deployment = DeploymentConfig.model_validate(
        {
            "edition": "server",
            "storage": {
                "backend": "postgres",
                "dsn": dsn,
                "schema_name": f"ghsci_mig_{uuid4().hex[:12]}",
                "data_dir": str(data),
                "uploads_dir": str(data / "uploads"),
            },
        }
    )
    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    try:
        pid = ProjectId(uuid4())
        manager.open_control_plane().project_config.save_draft(
            pid,
            name="Turin",
            codename="turin",
            config={"name": "Turin", "codename": "turin"},
            create_if_absent=True,
            owner_id=OWNER,
        )
        manager.close_control_plane()
        assert postgres_anchor(backend, pid) is None

        assert migrate(deployment).ok

        assert postgres_anchor(backend, pid) == (OWNER, True)
    finally:
        manager.close_control_plane()
        backend.drop_schemas()  # type: ignore[attr-defined]
        backend.close()  # type: ignore[attr-defined]


def test_adopt_unowned_anchors_the_projects_it_adopts(tmp_path: Path) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci.auth.bootstrap import _adopt_unowned
    from ghsci.editions import load_edition_overlay
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.manager import StorageManager

    load_edition_overlay("server")
    deployment = DeploymentConfig.model_validate(
        {
            "edition": "server",
            "storage": {
                "backend": "postgres",
                "dsn": dsn,
                "schema_name": f"ghsci_adopt_{uuid4().hex[:12]}",
                "data_dir": str(tmp_path / "data"),
            },
        }
    )
    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    try:
        pid = ProjectId(uuid4())
        manager.open_control_plane().project_config.save_draft(
            pid,
            name="Orphan",
            codename="orphan",
            config={"name": "Orphan", "codename": "orphan"},
            create_if_absent=True,
        )
        manager.close_control_plane()
        assert postgres_anchor(backend, pid) is None

        assert _adopt_unowned(deployment, OWNER) == 0

        assert postgres_anchor(backend, pid) == (OWNER, True)
    finally:
        manager.close_control_plane()
        backend.drop_schemas()  # type: ignore[attr-defined]
        backend.close()  # type: ignore[attr-defined]


def test_the_plane_is_the_only_project_store(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(app_over(backend, tmp_path))
        pid = str(uuid4())
        assert (
            client.put(
                f"/api/v1/projects/{pid}/draft?create_if_absent=true",
                json={"name": "Atlas", "codename": "atlas"},
            ).status_code
            == 200
        )

        assert pid in {p["project_id"] for p in client.get("/api/v1/projects").json()}
        (count,) = backend._global_con.execute(  # noqa: SLF001 - the frozen table
            "SELECT count(*) FROM projects"
        ).fetchone()
        assert count == 0
