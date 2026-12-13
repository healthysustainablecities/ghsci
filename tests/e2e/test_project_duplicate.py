"""Tier 5 — ``POST /api/v1/projects/{project_id}/duplicate``.

A copy is a new project with the source's settings under a new name: no data,
no runs. The client picks the copy's id, so a retry lands on the copy already
made, and an id that names any other project is refused.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane

pytestmark = pytest.mark.e2e


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )


def _create(client: TestClient, name: str, **settings: Any) -> str:
    project_id = str(uuid4())
    resp = client.put(
        f"/api/v1/projects/{project_id}/draft?create_if_absent=true",
        json={"name": name, "codename": name.lower(), **settings},
    )
    assert resp.status_code == 200, resp.text
    return project_id


def _duplicate(client: TestClient, source: str, copy_id: str, name: str) -> Any:
    return client.post(
        f"/api/v1/projects/{source}/duplicate",
        json={"project_id": copy_id, "name": name},
    )


def test_a_copy_has_the_settings_under_its_own_name(client: TestClient) -> None:
    source = _create(client, "Parma", target_year=2026, country={"code": "IT"})
    copy_id = str(uuid4())

    resp = _duplicate(client, source, copy_id, "Parma (copy)")

    assert resp.status_code == 201, resp.text
    copy = resp.json()
    assert copy["project_id"] == copy_id
    assert copy["name"] == "Parma (copy)"
    assert copy["codename"] != "parma"
    draft = client.get(f"/api/v1/projects/{copy_id}/draft").json()
    assert draft["target_year"] == 2026
    assert draft["country"] == {"code": "IT"}
    original = client.get(f"/api/v1/projects/{source}/draft").json()
    assert original["name"] == "Parma"
    assert original["codename"] == "parma"


def test_a_retry_returns_the_copy_already_made(client: TestClient) -> None:
    source = _create(client, "Turin", target_year=2026)
    copy_id = str(uuid4())

    first = _duplicate(client, source, copy_id, "Turin (copy)")
    again = _duplicate(client, source, copy_id, "Turin (copy)")

    assert first.status_code == again.status_code == 201, again.text
    identity = ("project_id", "name", "codename")
    assert {k: again.json()[k] for k in identity} == {
        k: first.json()[k] for k in identity
    }
    assert len(client.get("/api/v1/projects").json()) == 2


def test_an_id_that_names_another_project_is_refused(client: TestClient) -> None:
    source = _create(client, "Rome", target_year=2026)
    other = _create(client, "Milan", target_year=2024)

    resp = _duplicate(client, source, other, "Rome (copy)")

    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "project_id_taken"
    untouched = client.get(f"/api/v1/projects/{other}/draft").json()
    assert untouched["name"] == "Milan"
    assert untouched["target_year"] == 2024


def test_a_project_that_does_not_exist_cannot_be_copied(client: TestClient) -> None:
    resp = _duplicate(client, str(uuid4()), str(uuid4()), "Nowhere (copy)")

    assert resp.status_code == 404, resp.text
