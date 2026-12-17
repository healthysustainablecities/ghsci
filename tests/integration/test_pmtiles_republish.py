"""A tile archive republished under the same generation is a new URL.

An archive is named for what it was built from, so new rows under an unchanged
map generation publish a new archive. The archive URL answers
``Cache-Control: immutable``, so the bytes behind a URL may never change. They
used to: a rebuild rewrote the same file under the same ``?v=``, so a browser
kept the old tiles for a year; the manifest cache, keyed by generation, never
noticed; and the asset registry, first write wins on the URI, went on
describing the first build. Real tippecanoe, real DuckDB, real HTTP app.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import ghsci.spatial.pmtiles as pmtiles_module
from ghsci.api import create_app
from ghsci.api.map_generation import MapGeneration
from ghsci.settings import DeploymentConfig
from ghsci.spatial.pmtiles import TileBuildSpec, materialize_pmtiles
from ghsci.storage.ids import ProjectId
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import attach_workflow_plane, make_control_plane
from tests.integration.test_layers_api import (
    _build_generation,
    _config,
    _seed_features,
    _write,
)

pytestmark = [pytest.mark.integration]

_SPEC = TileBuildSpec("sample_point", minzoom=0, maxzoom=2)


@dataclass
class _Served:
    client: TestClient
    project_id: ProjectId
    project: Any
    generation: MapGeneration
    artifact_root: Path
    _backend: Any
    _refs: Any

    def add_point(self) -> None:
        """One more sample point: new rows under the same generation."""
        _seed_sample_points(
            self._backend, self.project_id, refs=[f"extra_{next(self._refs)}"]
        )

    def publish(self) -> None:
        """The tile build a run ends with."""
        materialize_pmtiles(
            project_backend=self.project,
            artifact_root=self.artifact_root,
            data_generation=self.generation.data_generation,
            specs=(_SPEC,),
        )

    def layer(self) -> dict[str, Any]:
        """The layer as the layers manifest advertises it."""
        manifest = self.client.get(f"/api/v1/projects/{self.project_id}/layers").json()
        return next(
            layer
            for layer in manifest["layers"]
            if layer["type_slug"] == _SPEC.type_slug
        )

    def workspace_layer(self) -> dict[str, Any]:
        """The same layer as the workspace (the analysis page's source) has it."""
        prepared = self.client.get(
            f"/api/v1/projects/{self.project_id}/workspace"
        ).json()["prepared_layers"]
        return next(
            layer
            for layer in prepared["items"]
            if layer["type_slug"] == _SPEC.type_slug
        )


@pytest.fixture
def served(tmp_path: Path) -> Iterator[_Served]:
    if shutil.which("tippecanoe") is None:
        pytest.skip("tippecanoe is not installed")
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        app.state.deployment = DeploymentConfig(storage={"data_dir": str(tmp_path)})
        project_id = ProjectId(uuid4())
        seed_project(app.state.control_plane.project_config, project_id, _config())
        _seed_features(backend, project_id)
        _seed_sample_points(backend, project_id)
        yield _Served(
            client=TestClient(app),
            project_id=project_id,
            project=backend.open_project_backend(project_id),
            generation=_build_generation(backend, app.state.control_plane, project_id),
            artifact_root=tmp_path / "artifacts" / str(project_id),
            _backend=backend,
            _refs=count(),
        )


def _seed_sample_points(
    backend: Any, project_id: ProjectId, refs: list[str] | None = None
) -> None:
    pb = backend.open_project_backend(project_id)
    ftype = pb.feature_type.upsert_feature_type(
        type_slug=_SPEC.type_slug, name="Sample points", geometry_family="polygon"
    ).id
    [cell] = pb.feature.list_current_features(feature_type_slug="grid_cell", limit=1)
    pb.feature.bulk_insert_features(
        [
            _write(
                ftype_id=ftype,
                slug=_SPEC.type_slug,
                src_id=cell.source_id,
                ref=ref,
            )
            for ref in refs or ["point_0", "point_1"]
        ]
    )


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def test_new_rows_are_served_from_a_new_archive_url(served: _Served) -> None:
    served.publish()
    before = served.layer()
    first = served.client.get(before["pmtiles_url"])
    assert first.headers["cache-control"].endswith("immutable")

    # New rows; nothing about the generation moves.
    served.add_point()
    served.publish()
    after = served.layer()
    second = served.client.get(after["pmtiles_url"])

    # The premise: the version the old design keyed everything by cannot tell
    # these two builds apart...
    assert (
        served.client.get(f"/api/v1/projects/{served.project_id}/layers").json()[
            "version"
        ]
        == served.generation.version
    )
    # ...yet the tiles differ, so the URL must.
    assert _sha(first.content) != _sha(second.content)
    assert after["pmtiles_url"] != before["pmtiles_url"]
    # What the URL promised then is still true: its bytes are the ones it named.
    assert _sha(served.client.get(before["pmtiles_url"]).content) == _sha(first.content)


def test_the_workspace_follows_a_republished_archive(served: _Served) -> None:
    """The analysis page paints from the workspace's copy of the layers; a
    manifest cached under an unchanged generation must not outlive a republish."""
    served.publish()
    before = served.workspace_layer()

    served.add_point()
    served.publish()
    after = served.workspace_layer()

    assert after["pmtiles_url"] != before["pmtiles_url"]
    assert after["pmtiles_url"] == served.layer()["pmtiles_url"]


def test_an_unchanged_rerun_keeps_its_archive_and_url(served: _Served) -> None:
    served.publish()
    before = served.layer()
    built = {
        path: path.stat().st_mtime_ns
        for path in served.artifact_root.rglob("*.pmtiles")
    }

    served.publish()

    assert served.layer()["pmtiles_url"] == before["pmtiles_url"]
    assert {
        path: path.stat().st_mtime_ns
        for path in served.artifact_root.rglob("*.pmtiles")
    } == built


def test_the_previous_archive_stays_until_it_is_two_behind(served: _Served) -> None:
    """A client holding the manifest from before a publish keeps asking for its
    URL until it refetches, so one predecessor stays; older ones are deleted."""
    urls = []
    for _ in range(3):
        served.add_point()
        served.publish()
        urls.append(served.layer()["pmtiles_url"])

    oldest, previous, current = (served.client.get(url).status_code for url in urls)
    assert (oldest, previous, current) == (404, 200, 200)


@pytest.mark.parametrize("doubt", ["forced", "unkeyed"])
def test_a_doubtful_build_gets_a_new_name_instead_of_rewriting_one(
    served: _Served, monkeypatch: pytest.MonkeyPatch, doubt: str
) -> None:
    """Any doubt rebuilds — a forced rebuild, a key that cannot be computed —
    but never over an existing name: that is the promise the URL carries."""
    served.publish()
    before = served.layer()["pmtiles_url"]
    original = served.client.get(before).content

    if doubt == "forced":
        monkeypatch.setenv("GHSCI_TILES_FORCE_REBUILD", "1")
    else:

        def cannot_key(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("inputs unreadable")

        monkeypatch.setattr(pmtiles_module, "_archive_inputs", cannot_key)
    served.publish()

    assert served.layer()["pmtiles_url"] != before
    assert served.client.get(before).content == original


def test_a_revision_is_never_taken_as_a_path(served: _Served) -> None:
    served.publish()
    url = served.layer()["pmtiles_url"].split("&r=")[0]

    for junk in ("../sample_point", "x" * 12, "A" * 12, "0" * 11, ""):
        response = served.client.get(f"{url}&r={junk}")
        assert response.status_code == 404, (junk, response.status_code)
        assert "immutable" not in response.headers.get("cache-control", "")
