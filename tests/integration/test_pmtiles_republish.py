"""A baked tile archive republished under the same generation is a new URL.

An indicator-only recompute keeps the map generation (config hash and the
data-preparation run id both stay) yet rebuilds the baked archive, because its
inputs — the current result sets — changed. The archive URL answers
``Cache-Control: immutable``, so the bytes behind a URL may never change. They
used to: the rebuild rewrote the same file under the same ``?v=``, so a browser
kept the old tiles for a year; the manifest cache, keyed by generation, never
noticed; and the asset registry, first write wins on the URI, went on
describing the first build (a stale baked list). Real tippecanoe, real
DuckDB, real HTTP app.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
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
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IndicatorResultGenerationId,
    ProjectId,
    TaskId,
)
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import attach_workflow_plane, make_control_plane
from tests.integration.test_layers_api import (
    _build_generation,
    _config,
    _seed_features,
    _write,
)

pytestmark = [pytest.mark.integration]

# A baked layer the map still draws as vector tiles: the grid is a value raster
# (ADR 0027), so its archive is never advertised.
_BAKED = TileBuildSpec("sample_point", minzoom=0, maxzoom=2, bake_indicators=True)


@dataclass
class _Served:
    client: TestClient
    project_id: ProjectId
    project: Any
    generation: MapGeneration
    artifact_root: Path
    _fingerprints: Any

    def recompute(self, slug: str, value: float) -> None:
        """One indicator's new result set, published as the current one."""
        self.project.indicator_catalog.sync(
            CatalogManifest(
                definitions=[
                    IndicatorDefinitionRow(
                        slug=slug,
                        name=slug.title(),
                        version="v1",
                        status="active",
                        computation_kind="direct",
                        implementation_ref=f"ghsci.indicators:{slug}",
                        result_grain="feature",
                        value_type="numeric",
                        synced_at=datetime.now(UTC),
                    )
                ],
                inputs=[],
                dependencies=[],
                manifest_hash=f"h-{uuid4().hex[:6]}",
            )
        )
        result_set = self.project.indicator_result.open_result_set(
            indicator_slug=slug,
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            network_mode="walking",
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={},
            input_fingerprint=f"fp-{next(self._fingerprints)}",
            code_version="test",
        )
        cells = self.project.feature.list_current_features(
            feature_type_slug=_BAKED.type_slug, limit=10
        )
        self.project.indicator_result.write_results_and_complete(
            result_set.id,
            [
                IndicatorResultRow(
                    result_set_id=result_set.id,
                    feature_id=cell.id,
                    value_type="numeric",
                    value_numeric=value,
                    quality_flag="ok",
                    computed_at=datetime.now(UTC),
                )
                for cell in cells
            ],
            completed_at=datetime.now(UTC),
        )
        published = self.project.indicator_result.current_succeeded_sets_by_slug(
            network_mode="walking"
        )
        published[slug] = result_set
        self.project.indicator_result.publish_generation(
            generation_id=IndicatorResultGenerationId(uuid4()),
            scenario_id=None,
            network_mode="walking",
            config_snapshot_id=result_set.config_snapshot_id,
            result_set_ids=[item.id for item in published.values()],
            published_at=datetime.now(UTC),
        )

    def publish(self) -> None:
        """The baked tile build an indicator run ends with."""
        materialize_pmtiles(
            project_backend=self.project,
            artifact_root=self.artifact_root,
            data_generation=self.generation.data_generation,
            specs=(_BAKED,),
        )

    def layer(self) -> dict[str, Any]:
        """The baked layer as the layers manifest advertises it."""
        manifest = self.client.get(f"/api/v1/projects/{self.project_id}/layers").json()
        return next(
            layer
            for layer in manifest["layers"]
            if layer["type_slug"] == _BAKED.type_slug
        )

    def workspace_layer(self) -> dict[str, Any]:
        """The same layer as the workspace (the analysis page's source) has it."""
        prepared = self.client.get(
            f"/api/v1/projects/{self.project_id}/workspace"
        ).json()["prepared_layers"]
        return next(
            layer
            for layer in prepared["items"]
            if layer["type_slug"] == _BAKED.type_slug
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
        app.state.control_plane.project_config.save_intent(project_id, _config())
        _seed_features(backend, project_id)
        _seed_sample_points(backend, project_id)
        yield _Served(
            client=TestClient(app),
            project_id=project_id,
            project=backend.open_project_backend(project_id),
            generation=_build_generation(backend, app.state.control_plane, project_id),
            artifact_root=tmp_path / "artifacts" / str(project_id),
            _fingerprints=count(),
        )


def _seed_sample_points(backend: Any, project_id: ProjectId) -> None:
    pb = backend.open_project_backend(project_id)
    ftype = pb.feature_type.upsert_feature_type(
        type_slug=_BAKED.type_slug, name="Sample points", geometry_family="polygon"
    ).id
    [cell] = pb.feature.list_current_features(feature_type_slug="grid_cell", limit=1)
    pb.feature.bulk_insert_features(
        [
            _write(
                ftype_id=ftype,
                slug=_BAKED.type_slug,
                src_id=cell.source_id,
                ref=f"point_{i}",
            )
            for i in range(2)
        ]
    )


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def test_recomputed_results_are_served_from_a_new_archive_url(served: _Served) -> None:
    served.recompute("walkability", 1.0)
    served.publish()
    before = served.layer()
    first = served.client.get(before["pmtiles_url"])
    assert first.headers["cache-control"].endswith("immutable")

    # An indicator-only recompute: a new result for one indicator, a new one for
    # another. Nothing about the generation moves.
    served.recompute("walkability", 9.0)
    served.recompute("greenspace", 3.0)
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
    # And the manifest describes the archive it advertises, not the first one
    # ever registered under the generation.
    assert sorted(before["baked_result_sets"]) == ["walkability"]
    assert sorted(after["baked_result_sets"]) == ["greenspace", "walkability"]


def test_the_workspace_follows_a_republished_archive(served: _Served) -> None:
    """The analysis page paints from the workspace's copy of the layers; a
    manifest cached under an unchanged generation must not outlive a republish."""
    served.recompute("walkability", 1.0)
    served.publish()
    before = served.workspace_layer()

    served.recompute("walkability", 9.0)
    served.publish()
    after = served.workspace_layer()

    assert after["pmtiles_url"] != before["pmtiles_url"]
    assert after["pmtiles_url"] == served.layer()["pmtiles_url"]


def test_an_unchanged_rerun_keeps_its_archive_and_url(served: _Served) -> None:
    served.recompute("walkability", 1.0)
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
    for value in (1.0, 2.0, 3.0):
        served.recompute("walkability", value)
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
    served.recompute("walkability", 1.0)
    served.publish()
    before = served.layer()["pmtiles_url"]
    original = served.client.get(before).content

    if doubt == "forced":
        monkeypatch.setenv("GHSCI_TILES_FORCE_REBUILD", "1")
    else:

        def cannot_key(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("result sets unreadable")

        monkeypatch.setattr(pmtiles_module, "_archive_inputs", cannot_key)
    served.publish()

    assert served.layer()["pmtiles_url"] != before
    assert served.client.get(before).content == original


def test_a_revision_is_never_taken_as_a_path(served: _Served) -> None:
    served.recompute("walkability", 1.0)
    served.publish()
    url = served.layer()["pmtiles_url"].split("&r=")[0]

    for junk in ("../sample_point", "x" * 12, "A" * 12, "0" * 11, ""):
        response = served.client.get(f"{url}&r={junk}")
        assert response.status_code == 404, (junk, response.status_code)
        assert "immutable" not in response.headers.get("cache-control", "")


def test_an_unbaked_layer_is_named_by_its_geometry_and_keeps_its_name(
    served: _Served,
) -> None:
    """With nothing baked the archive is named for its rows alone, so a
    re-publish of the same rows is the same URL."""
    served.publish()
    unbaked = served.layer()
    assert "&r=" in unbaked["pmtiles_url"]
    assert unbaked["baked_result_sets"] == {}
    assert served.client.get(unbaked["pmtiles_url"]).status_code == 200

    served.publish()
    assert served.layer()["pmtiles_url"] == unbaked["pmtiles_url"]
