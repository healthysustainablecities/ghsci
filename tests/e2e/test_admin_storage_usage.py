"""Tier 5 — the storage sweep, over a real deployment.

These need ``create_app_from_deployment``: the sweep reads
``app.state.deployment``, writes the control plane, and only exists inside the
lifespan. The other admin e2e file builds its client from the documentation app,
which wires none of that.

What is pinned here is the difference between "not measured" and "measured
zero", and the fact that a factory reset takes the measurements with it.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests._support.admin_app import admin_deployment_client

_USERS = "/api/v1/admin/users"
_REFRESH = f"{_USERS}/usage/refresh"


@pytest.fixture
def admin_client(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    with admin_deployment_client(tmp_path, capsys, monkeypatch) as client:
        yield client


def _sweep(client: TestClient) -> dict:
    """Start a sweep and wait for it. The lifespan child polls its request event
    on a 2s tick, so this waits a little longer than that."""

    started = client.post(_REFRESH)
    assert started.status_code == 202, started.text
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        status = client.get(_REFRESH).json()
        if not status["running"] and status["finished_at"] is not None:
            return status
        if status["error"]:
            return status
        time.sleep(0.25)
    raise AssertionError("the sweep did not finish")


def _row(client: TestClient, email: str) -> dict:
    page = client.get(_USERS).json()
    return next(row for row in page["items"] if row["email"] == email)


@pytest.mark.e2e
def test_a_sweep_measures_every_account_and_stamps_the_time(
    admin_client: TestClient,
) -> None:
    """An account with nothing on disk measures ZERO — which is a different
    statement from "not measured", and the console renders them differently."""

    before = _row(admin_client, "admin@example.org")
    assert before["usage"]["storage_bytes"] is None, "nothing measured yet"

    status = _sweep(admin_client)
    assert status["error"] is None, status
    assert status["accounts_total"] == 1
    assert status["accounts_done"] == 1

    after = _row(admin_client, "admin@example.org")
    assert after["usage"]["storage_bytes"] == 0
    assert after["usage"]["storage_measured_at"] is not None


@pytest.mark.e2e
def test_project_bytes_are_attributed_to_the_owner(admin_client: TestClient) -> None:
    """The number that answers "who is filling the disk"."""

    admin = _row(admin_client, "admin@example.org")
    project_id = str(uuid.uuid4())
    backend = admin_client.app.state.backend
    backend.project_config.save_draft(
        project_id,
        name="Las Palmas",
        codename="las-palmas",
        config={},
        create_if_absent=True,
        owner_id=admin["id"],
    )
    deployment = admin_client.app.state.deployment
    project_dir = Path(deployment.storage.project_db_dir) / project_id
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "project.duckdb").write_bytes(b"x" * 2048)

    status = _sweep(admin_client)
    assert status["error"] is None, status

    measured = _row(admin_client, "admin@example.org")["usage"]
    assert measured["storage_bytes"] == 2048

    detail = admin_client.get(f"{_USERS}/{admin['id']}").json()
    assert detail["storage"]["project_data_bytes"] == 2048
    assert detail["storage"]["uploads_bytes"] == 0
    assert detail["storage"]["total_bytes"] == 2048


@pytest.mark.e2e
def test_a_second_refresh_while_one_runs_is_refused(admin_client: TestClient) -> None:
    """Ten clicks would otherwise be ten traversals of the same tree racing to
    write the same table, last writer winning with an arbitrary timestamp."""

    first = admin_client.post(_REFRESH)
    assert first.status_code == 202, first.text
    second = admin_client.post(_REFRESH)

    if second.status_code == 409:
        assert second.json()["code"] == "usage_refresh_in_progress"
    else:
        # The first sweep can finish before the second request lands — this
        # installation has one account and no files. Not a failure; the 409 path
        # is asserted deterministically in tests/unit/api/test_usage_sweep.py.
        assert second.status_code == 202, second.text


@pytest.mark.e2e
def test_a_factory_reset_takes_the_measurements_with_it(
    admin_client: TestClient,
) -> None:
    """The reason this cache lives in the control plane rather than beside the
    identities — but the ONLINE reset keeps the control plane as a FILE and
    purges its tables by hand, so the purge had to be wired explicitly. Without
    it the console reports a confident footprint for data deleted seconds ago.
    """

    _sweep(admin_client)
    assert _row(admin_client, "admin@example.org")["usage"]["storage_measured_at"]

    reset = admin_client.post(
        "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
    )
    assert reset.status_code in (204, 200), reset.text

    after = _row(admin_client, "admin@example.org")["usage"]
    assert after["storage_bytes"] is None, "measurements did not survive the reset"
    assert after["storage_measured_at"] is None
