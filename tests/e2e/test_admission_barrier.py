"""Tier 5 — the deploy admission barrier over HTTP.

A deploy that swapped the release out from under a running apply would leave a
half-written project database. So the switch waits for real quiescence — and
"we stopped sending traffic at the proxy" is not evidence of it: a request
already past the proxy can still start a run. The evidence is the API refusing
the lease itself, which is what these tests pin.

Reads must keep serving throughout. A deploy that made the site unavailable for
the length of a drain would be a deploy nobody runs.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.e2e


def test_marker_blocks_mutations_but_reads_keep_serving(tmp_path: Path) -> None:
    marker = tmp_path / ".apply-blocked"
    with duckdb_backend(tmp_path / "db") as backend:
        client = TestClient(create_app(backend, admission_marker_path=marker))

        # Baseline: mutations work and admission reports clear.
        pid = str(uuid4())
        assert client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "Turin", "codename": "turin"},
        ).status_code in (200, 201)
        state = client.get("/api/v1/system/admission").json()
        assert state == {
            "blocked": False,
            "shared_lease_count": 0,
            "idle": True,
            "marker_path": str(marker),
        }

        marker.touch()

        blocked = client.put(
            f"/api/v1/projects/{uuid4()}/draft?create_if_absent=true",
            json={"name": "Late", "codename": "late"},
        )
        assert blocked.status_code == 503, blocked.text
        assert client.get("/api/v1/system/admission").json()["blocked"] is True

        # Reads are unaffected — they take no lease.
        assert client.get("/api/v1/projects").status_code == 200
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/system/storage").status_code == 200

        marker.unlink()

        resumed = client.put(
            f"/api/v1/projects/{uuid4()}/draft?create_if_absent=true",
            json={"name": "After", "codename": "after"},
        )
        assert resumed.status_code in (200, 201), resumed.text
        assert client.get("/api/v1/system/admission").json()["blocked"] is False


def test_no_marker_configured_never_blocks(tmp_path: Path) -> None:
    """The default. A deployment that never sets the path must behave exactly as
    before — the barrier is opt-in, and a missing setting must not read as
    "blocked"."""
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(create_app(backend))
        state = client.get("/api/v1/system/admission").json()
        assert state["blocked"] is False
        assert state["marker_path"] is None
        assert client.put(
            f"/api/v1/projects/{uuid4()}/draft?create_if_absent=true",
            json={"name": "X", "codename": "x"},
        ).status_code in (200, 201)
