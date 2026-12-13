"""Tier 2 — a run of a project whose link has a key (plan GTFS-5).

The data-preparation phase freezes the configuration (the snapshot), hands it to
the worker and resolves the loaders' params from it. None of the three may hold
a link's key: the run gets it on its own, for the fetch.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.auth.key_ring import KeyRing
from ghsci.launch.gtfs_link_keys import GtfsLinkKeys
from ghsci.settings import DatasetMetadata, DeploymentConfig, SourceSelection
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_population_source, make_project_config
from ghsci.workflow.phase_thunks import data_preparation_thunks

pytestmark = pytest.mark.unit

_RING = "v1:" + base64.urlsafe_b64encode(b"t" * 32).decode()


def _link(feed_id: str, url: str) -> SourceSelection:
    return SourceSelection(
        loader="gtfs_loader",
        preset=None,
        metadata=DatasetMetadata(
            title=feed_id, attribution=feed_id, license="Unknown", citations=[feed_id]
        ),
        params={
            "fetch": {
                "provider": "url",
                "feed_id": feed_id,
                "url": url,
                "sha256": "a" * 64,
            },
            "representative_date": "20240515",
        },
    )


class _Repo:
    def __init__(self, draft: dict[str, Any]) -> None:
        self.draft = draft
        self.snapshots: list[Any] = []

    def get_draft(self, _pid: Any) -> dict[str, Any]:
        return self.draft

    def get_project(self, pid: Any) -> Any:
        raise UnknownProjectError(str(pid))

    def create_snapshot(self, _pid: Any, config: Any, **_: Any) -> Any:
        self.snapshots.append(config)
        return SimpleNamespace(id=uuid4())


def test_the_run_gets_the_link_keys_and_its_records_do_not(tmp_path: Path) -> None:
    pid = ProjectId(uuid4())
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        keys = GtfsLinkKeys(KeyRing(_RING, name="RING"), plane.project_secret)
        config = make_project_config(
            population=make_population_source(),
            gtfs=[
                # Saved since the change: its key is in the project's store.
                _link("link-1", "https://feeds.example/a.zip?api_key=s3cr3t"),
                # Pinned in a snapshot before it: its key still in the link.
                _link("link-2", "https://other.example/b.zip?token=t0k3n"),
            ],
        )
        draft = json.loads(config.model_dump_json(by_alias=True))
        draft["sources"]["gtfs"] = draft["sources"]["gtfs"][:1]
        draft = keys.keep(pid, draft, stored=lambda: None)
        draft["sources"]["gtfs"].append(
            json.loads(config.sources.gtfs[1].model_dump_json())
        )
        repo = _Repo(draft)
        factory = data_preparation_thunks(
            plane=SimpleNamespace(
                workflow=SimpleNamespace(list_tasks=lambda _id: []),
                project_config=repo,
            ),
            on_phase_terminal=None,
            link_keys=keys,
        )
        build_job, _ = factory(
            context=SimpleNamespace(deployment=DeploymentConfig()),
            backend=SimpleNamespace(),
            paths=SimpleNamespace(
                uploads_dir=None,
                uploads_max_size_bytes=None,
                staging_dir=None,
                scratch_root=tmp_path,
                data_root=None,
                artifact_root=tmp_path,
                cache_root=tmp_path,
                cache_catalog_path=None,
            ),
            workflow=SimpleNamespace(
                config_snapshot_id=None,
                project_id=str(pid),
                id=str(uuid4()),
                source_preflight_completed=True,
                source_update_mode="use_available",
                code_version="test",
                trace_context=None,
            ),
            phase=SimpleNamespace(id=str(uuid4())),
        )
        job = build_job()
    finally:
        plane.close()
    assert job.gtfs_link_queries == {
        "link-1": "api_key=s3cr3t",
        "link-2": "token=t0k3n",
    }
    for record in (
        repo.snapshots[0].model_dump_json(),
        job.config_json,
        json.dumps(job.canonical_gtfs_params),
    ):
        assert "s3cr3t" not in record and "t0k3n" not in record
