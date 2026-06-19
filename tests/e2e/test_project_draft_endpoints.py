"""Tier 5 — project draft + list endpoints.

The draft path is the **incremental authoring** surface: it persists a
partial, possibly-incomplete config (no full ``ProjectConfig``
validation) so the web store can autosave section-by-section. List
powers the project selector. Completeness is enforced only at apply.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


def _partial(name: str = "Atlas", codename: str = "atlas") -> dict:
    # Deliberately INCOMPLETE — no metric_crs / country / sources. This
    # would 422 on save_intent/apply, but the draft path accepts it.
    return {
        "name": name,
        "codename": codename,
        "region": {"kind": "bounds", "bbox": [-7.7, 33.4, -7.6, 33.5]},
    }


@pytest.mark.e2e
def test_put_then_get_draft_round_trips_partial_config(client: TestClient) -> None:
    pid = str(uuid4())
    put = client.put(f"/api/v1/projects/{pid}/draft", json=_partial())
    assert put.status_code == 200, put.text
    assert put.json()["codename"] == "atlas"

    got = client.get(f"/api/v1/projects/{pid}/draft")
    assert got.status_code == 200, got.text
    assert got.json() == _partial()


@pytest.mark.e2e
def test_partial_draft_is_200_not_422(client: TestClient) -> None:
    """The core promise: an incomplete config saves cleanly as a draft
    where save_intent would reject it."""
    pid = str(uuid4())
    incomplete = {"name": "Atlas", "codename": "atlas"}  # no region/sources/crs
    assert (
        client.put(f"/api/v1/projects/{pid}/draft", json=incomplete).status_code == 200
    )


@pytest.mark.e2e
def test_draft_requires_identity(client: TestClient) -> None:
    pid = str(uuid4())
    # Missing name+codename → 400 (identity is needed for the projects row).
    resp = client.put(f"/api/v1/projects/{pid}/draft", json={"region": {}})
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "request_validation_failed"


@pytest.mark.e2e
def test_get_draft_unknown_is_404(client: TestClient) -> None:
    resp = client.get(f"/api/v1/projects/{uuid4()}/draft")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


@pytest.mark.e2e
def test_list_projects_lists_drafted(client: TestClient) -> None:
    p1, p2 = str(uuid4()), str(uuid4())
    client.put(f"/api/v1/projects/{p1}/draft", json=_partial("A", "a"))
    client.put(f"/api/v1/projects/{p2}/draft", json=_partial("B", "b"))

    resp = client.get("/api/v1/projects")
    assert resp.status_code == 200, resp.text
    ids = {row["project_id"] for row in resp.json()}
    assert ids == {p1, p2}
    assert {row["codename"] for row in resp.json()} == {"a", "b"}


@pytest.mark.e2e
def test_resave_draft_updates_identity_and_body(client: TestClient) -> None:
    pid = str(uuid4())
    client.put(f"/api/v1/projects/{pid}/draft", json=_partial("Atlas", "atlas"))
    updated = {"name": "Atlas v2", "codename": "atlas-v2", "target_year": 2030}
    client.put(f"/api/v1/projects/{pid}/draft", json=updated)

    assert client.get(f"/api/v1/projects/{pid}/draft").json() == updated
    listed = client.get("/api/v1/projects").json()
    assert listed[0]["name"] == "Atlas v2"
    assert listed[0]["codename"] == "atlas-v2"
