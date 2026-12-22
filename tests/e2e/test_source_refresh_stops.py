"""Tier 5 — a source refresh that stops midway does not leave the project current.

The engine contract tests pin the rule on a hand-built plan. This is the same
sequence through the HTTP route, the command service, the engine and a real
control plane, with only loader execution stubbed: the stub chain's region loader
commits, then its grid loader raises — a refresh that died with the store half
rewritten.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    run_workflow,
    seed_draft,
    start_workflow,
    wait_for_workflow,
    workflow_config,
)

pytestmark = pytest.mark.e2e

_DATA_PREP = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
}
_REFRESH = {
    "scope": "through_descendants",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
    "recompute_policy": "always",
    # A refresh that always rewrites: with identical sources, a plain check lets
    # every loader rehydrate, and nothing would be left half done to fail.
    "source_update_mode": "force_redownload",
}


@pytest.fixture
def stopped_refresh(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """A project whose data preparation is published and current, then a
    refresh of it that fails after its region loader committed."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    # The loader classes the first run registered, now made to fail: a second
    # chain could not register the same roles again.
    _region, grid = stub_apply_chain["args"]["loader_classes"]

    def derive(self: Any, ctx: Any, upstreams: Any) -> Any:
        raise RuntimeError("stub grid loader: forced failure")

    monkeypatch.setattr(grid, "derive", derive)
    assert run_workflow(workflow_client, pid, **_REFRESH)["status"] == "failed"
    return pid


def test_after_a_failed_refresh_the_next_default_run_starts_at_data_preparation(
    workflow_client: TestClient, stopped_refresh: str
) -> None:
    """Planning trusts the pointer: left current, it would start at the
    indicators, over a store the refresh half rewrote."""
    status, body = start_workflow(workflow_client, stopped_refresh)

    assert status == 202, body
    assert body["phases"][0]["phase_key"] == "data_preparation"
    wait_for_workflow(workflow_client, body["workflow_run_id"])


def test_after_a_failed_refresh_checking_again_does_not_trust_the_advanced_pin(
    workflow_client: TestClient,
    stopped_refresh: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The OSM loader pins the new extract the moment it succeeds, so by the next
    check the remote matches the pin and the preflight would answer "unchanged"
    — about a store the failed run left half rewritten."""
    monkeypatch.setattr(
        "ghsci.api.workflow_service._sources_changed", lambda **_: False
    )

    status, body = start_workflow(
        workflow_client,
        stopped_refresh,
        **{**_REFRESH, "source_update_mode": "check_for_updates"},
    )

    assert status == 202, body
    wait_for_workflow(workflow_client, body["workflow_run_id"])


def test_an_update_check_runs_when_a_pinned_source_cannot_answer(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OSM unchanged is "nothing to do" only when every pinned source said so: a
    source with no cheap check (urban heat's GRDI, a timetable, WorldPop) is
    checked by the update run itself."""
    from ghsci.loaders.builtins.osm import OsmLoader
    from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin
    from ghsci.storage.sqlite.repositories.cache_catalog import (
        SqliteCacheCatalogRepository,
    )

    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    roles = ["osm"]

    def pins(self: Any, project_id: str, role: str) -> list[ProjectSourcePin]:
        if project_id != pid or role not in roles:
            return []
        return [
            ProjectSourcePin(
                project_id=pid,
                loader_role=role,
                provider="stub",
                source_key="selector",
                identity_sha256="pinned",
                selected_at=datetime.now(UTC),
            )
        ]

    monkeypatch.setattr(SqliteCacheCatalogRepository, "list_project_sources", pins)
    monkeypatch.setattr(OsmLoader, "source_changed", lambda pin, **_: False)

    check = {**_REFRESH, "source_update_mode": "check_for_updates"}

    status, body = start_workflow(workflow_client, pid, **check)
    assert (status, body["status"]) == (200, "nothing_to_do"), body

    roles.append("urban_heat")
    status, body = start_workflow(workflow_client, pid, **check)
    assert status == 202, body
    wait_for_workflow(workflow_client, body["workflow_run_id"])


def test_an_update_check_that_finds_a_newer_source_runs_as_an_update(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loaders must run in ``check_for_updates``: in ``use_available`` they
    are handed the project's old pin, so the run that found newer data would
    finish on the old data and report success."""
    from ghsci.loaders.runner import LoaderRunner

    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    modes: list[str] = []
    real_init = LoaderRunner.__init__

    def recording_init(self: LoaderRunner, *args: Any, **kwargs: Any) -> None:
        modes.append(kwargs.get("source_update_mode", "use_available"))
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(LoaderRunner, "__init__", recording_init)
    monkeypatch.setattr("ghsci.api.workflow_service._sources_changed", lambda **_: True)

    status, body = start_workflow(
        workflow_client,
        pid,
        **{**_REFRESH, "source_update_mode": "check_for_updates"},
    )
    assert status == 202, body
    wait_for_workflow(workflow_client, body["workflow_run_id"])

    assert modes == ["check_for_updates"]
