"""Tier 5 — a link saved with its key before plan GTFS-5 loses it at the API's start.

Projects saved before the change keep a pasted link as typed, its key in the
query string. The first start with a link ring moves each one into the
project's sealed store and saves the link without it; a start without a ring
leaves the project as it was (no key is lost, no project is locked out of its
autosave) and says which projects still hold one.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.storage.ids import ProjectId

pytestmark = pytest.mark.e2e

_KEYED = "https://feeds.example/city/g.zip?api_key=s3cr3t"
_KEPT = "https://feeds.example/city/g.zip"
_RING = "v1:" + base64.urlsafe_b64encode(b"r" * 32).decode()


def _app(tmp_path: Path, ring: str | None) -> Any:
    from ghsci.api import create_app_from_deployment
    from ghsci.settings.deployment import DeploymentConfig

    return create_app_from_deployment(
        DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path / "data"),
                    "uploads_dir": str(tmp_path / "data" / "uploads"),
                },
                "gtfs": {"link_secret_keys": ring} if ring else {},
            }
        )
    )


def _draft(codename: str) -> dict[str, Any]:
    return {
        "name": "Bay",
        "codename": codename,
        "sources": {
            "gtfs": [
                {
                    "loader": "gtfs_loader",
                    "preset": None,
                    "params": {
                        "fetch": {"provider": "url", "feed_id": "link-1", "url": _KEYED}
                    },
                    "metadata": {
                        "title": "Bay",
                        "attribution": "Bay",
                        "license": "Unknown",
                        "citations": [_KEPT],
                    },
                }
            ]
        },
    }


def test_a_link_key_saved_before_is_moved_out_at_the_first_start_with_a_ring(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pid = ProjectId(uuid4())
    app = _app(tmp_path, ring=None)
    with TestClient(app):
        # Written as the release before this one wrote it: the key in the link,
        # in the project and in the control plane's copy a workflow made of it.
        for repo in (app.state.backend, app.state.control_plane):
            repo.project_config.save_draft(
                pid,
                name="Bay",
                codename="bay",
                config=_draft("bay"),
                create_if_absent=True,
            )
    capsys.readouterr()
    with TestClient(_app(tmp_path, None)) as client:
        # No ring: the project is left as it was, and named (the app's own log
        # handler writes to stderr).
        assert _KEYED in client.get(f"/api/v1/projects/{pid}/draft").text
    logged = capsys.readouterr().err
    assert f"project {pid} keeps 1 timetable link key" in logged
    assert "s3cr3t" not in logged

    app = _app(tmp_path, ring=_RING)
    with TestClient(app) as client:
        draft = client.get(f"/api/v1/projects/{pid}/draft")
        assert draft.status_code == 200, draft.text
        assert "s3cr3t" not in draft.text
        assert draft.json()["sources"]["gtfs"][0]["params"]["fetch"]["url"] == _KEPT
        assert app.state.gtfs_link_keys.query(pid, "link-1", _KEPT) == "api_key=s3cr3t"
        stored = json.dumps(app.state.control_plane.project_config.get_draft(pid))
        assert "s3cr3t" not in stored
    # A second start finds nothing left to move.
    app = _app(tmp_path, ring=_RING)
    with TestClient(app):
        assert app.state.gtfs_link_keys.query(pid, "link-1", _KEPT) == "api_key=s3cr3t"


def test_a_ring_that_cannot_be_read_stops_the_start(tmp_path: Path) -> None:
    from ghsci.auth.key_ring import KeyRingError

    with pytest.raises(KeyRingError, match="GHSCI_GTFS__LINK_SECRET_KEYS"):
        _app(tmp_path, ring="v1:too-short")
