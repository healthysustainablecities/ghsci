"""Tier 4 — a project pinned to an OSM extract reruns after the cache evicted it.

Geofabrik publishes each region under one URL and replaces the file daily. A
project that ran on Monday is pinned to Monday's extract by its MD5; once the
cache's LRU budget has evicted that extract, the URL serves only Tuesday's. The
rerun must come from what the project already cut from Monday's bytes (the
clipped PBF and the GeoParquet parsed from it), proven by their recorded
digests, and read exactly what the first run read. With nothing of Monday's
left, it must say that a newer extract is available rather than call it
corruption.

The provider is faked at ``httpx``: the sandbox has no network, and the point is
what happens when it answers with a newer file.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.cache.maintenance import (
    enforce_shared_cache_budget,
    prune_stale_project_artifacts,
)
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins import osm as osm_module
from ghsci.loaders.builtins.network import _network_pbf_from_upstream
from ghsci.loaders.builtins.osm import (
    NewerOsmExtractAvailable,
    OsmExtractResolution,
    OsmLoader,
    OsmUpstreamValidator,
)
from ghsci.loaders.builtins.osm_assets import (
    PREPARED_OSM_METADATA_KEY,
    PreparedOsmAsset,
)
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.transaction import atomic
from tests._support.duckdb_backend import duckdb_backend
from tests.fixtures.osm_fixtures import write_tiny_pbf

pytestmark = pytest.mark.integration

_AOI = (7.40, 43.70, 7.45, 43.76)
_URL = "https://download.geofabrik.de/europe/monaco-latest.osm.pbf"


def _write_monday(path: Path) -> None:
    """The tiny Monaco extract plus a street far outside the AOI, so the clip
    is a different file from the extract it was cut from."""
    from osmium import FileProcessor, SimpleWriter
    from osmium.osm.mutable import Node, Way

    tiny = path.with_name("tiny.osm.pbf")
    write_tiny_pbf(tiny)
    with SimpleWriter(str(path)) as writer:
        for obj in FileProcessor(str(tiny)):
            if obj.is_node():
                writer.add_node(obj)
            elif obj.is_way():
                writer.add_way(obj)
        writer.add_node(Node(id=901, location=(9.10, 45.40)))
        writer.add_node(Node(id=902, location=(9.11, 45.41)))
        writer.add_way(Way(id=990, nodes=[901, 902], tags={"highway": "footway"}))


class _Provider:
    """Geofabrik as ``httpx`` sees it: one URL, one ``.md5`` sidecar, and a
    file that can be replaced by a newer one."""

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.downloads = 0

    def publish(self, body: bytes) -> None:
        self.body = body

    @property
    def md5(self) -> str:
        return hashlib.md5(self.body).hexdigest()  # noqa: S324

    def stream(self, _method: str, url: str, **_kwargs: Any) -> Any:
        assert url == _URL
        self.downloads += 1
        provider = self

        class _Response:
            status_code = 200
            headers: dict[str, str] = {}

            def __enter__(self) -> _Response:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

            def raise_for_status(self) -> None:
                return None

            def iter_bytes(self, _size: int) -> Iterator[bytes]:
                yield provider.body

        return _Response()

    def get(self, url: str, **_kwargs: Any) -> Any:
        assert url == _URL + ".md5"
        provider = self

        class _Sidecar:
            status_code = 200
            text = f"{provider.md5}  monaco-latest.osm.pbf\n"

        return _Sidecar()


@pytest.fixture
def pinned_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, Any]]:
    """A project with the region and OSM sources registered, a control plane
    holding its row, and a provider currently serving Monday's extract."""
    import httpx

    monday = tmp_path / "monday" / "monaco-latest.osm.pbf"
    monday.parent.mkdir()
    _write_monday(monday)
    provider = _Provider(monday.read_bytes())
    monkeypatch.setattr(httpx, "stream", provider.stream)
    monkeypatch.setattr(httpx, "get", provider.get)
    # The first resolution asks the provider for the extract and its MD5; after
    # that the catalog's pin answers without the network (``use_available``).
    monkeypatch.setattr(
        osm_module,
        "_resolve_auto_extract",
        lambda *_a, **_k: OsmExtractResolution(
            extract_id="Geofabrik_monaco",
            url=_URL,
            validator=OsmUpstreamValidator(kind="md5", value=provider.md5),
            extract_bounds=(7.0, 43.0, 8.0, 44.0),
        ),
    )
    # Clip even this small extract, through the portable extractor: the clip is
    # what a large extract leaves behind when its source is evicted.
    monkeypatch.setattr(osm_module._osm_clip, "MIN_CLIP_BYTES", 0)
    monkeypatch.setattr(osm_module._osm_clip, "_native_osmium_executable", lambda: None)

    project_id = ProjectId(uuid4())
    catalog_path = tmp_path / "control" / "global.sqlite"
    catalog_path.parent.mkdir()
    plane = SqliteControlPlane(catalog_path)
    with atomic(plane._con):  # noqa: SLF001 - the project row a pin refers to
        plane._con.execute(  # noqa: SLF001
            "INSERT INTO projects (id, codename, name, created_at) VALUES (?,?,?,?)",
            (str(project_id), "monaco", "Monaco", to_timestamp_text(datetime.now(UTC))),
        )
    with duckdb_backend(tmp_path / "db") as db:
        backend = db.open_project_backend(project_id)
        region_ftype = backend.feature_type.upsert_feature_type(
            type_slug="region", name="Region", geometry_family="polygon"
        )
        sources = {
            role: backend.source_catalog.register_or_get_source(
                slot_name=role,
                provider=provider_name,
                storage_type="vector",
                integration_role=role,
                loader=role,
                upstream_version="v1",
                preset_id=None,
                citation={
                    "title": "x",
                    "attribution": "x",
                    "license": "ODbL-1.0",
                    "citations": ["x"],
                },
            ).id
            for role, provider_name in (
                ("region", "custom"),
                ("osm", "OpenStreetMap"),
            )
        }
        snapshot_id = ConfigSnapshotId(uuid4())
        artifact_root = tmp_path / "artifacts" / str(project_id)

        def run() -> dict[str, Any]:
            return LoaderRunner(
                project_backend=backend,
                project_id=project_id,
                config_snapshot_id=snapshot_id,
                phase_run_id=RunId(uuid4()),
                scratch_dir=tmp_path / "scratch" / uuid4().hex,
                artifact_dir=artifact_root,
                cache_dir=tmp_path / "cache",
                cache_catalog_path=catalog_path,
                cache_enabled=True,
                registry=loader_registry,
            ).run(
                [RegionLoader, OsmLoader],
                sources=sources,
                params_by_role={
                    "region": {
                        "bounds": {"bbox": _AOI},
                        "feature_type_id": str(region_ftype.id),
                    },
                    "osm": {"aoi_bbox": _AOI},
                },
            )

        try:
            yield {
                "run": run,
                "provider": provider,
                "plane": plane,
                "project_id": project_id,
                "monday_sha256": hashlib.sha256(provider.body).hexdigest(),
                "cache_dir": tmp_path / "cache",
                "artifact_root": artifact_root,
            }
        finally:
            plane.close()


def _evict_the_extract(project: dict[str, Any]) -> None:
    """Lose the pinned extract. The size budget never takes it, even at its
    smallest; it goes another way (a disk replaced, a folder deleted by hand),
    so the catalog row and the bytes are dropped here directly."""
    catalog = project["plane"].cache_catalog
    enforce_shared_cache_budget(project["cache_dir"], catalog, max_bytes=0)
    assert list(project["cache_dir"].rglob("*.osm.pbf")) != []
    for artifact in catalog.list_retained_artifacts():
        shutil.rmtree(Path(artifact.landing_path).parent)
        catalog.delete_artifact(artifact.artifact_key)
    assert list(project["cache_dir"].rglob("*.osm.pbf")) == []


def test_a_pinned_project_reruns_from_its_clip_after_the_extract_is_evicted(
    pinned_project: dict[str, Any],
) -> None:
    project, provider, plane = (
        pinned_project,
        pinned_project["provider"],
        pinned_project["plane"],
    )
    monday_sha256 = project["monday_sha256"]

    first = project["run"]()["osm"]
    assert provider.downloads == 1
    # The pin names Monday's bytes, and the cached extract holding them is
    # retained for an off-host archive; the clip, other bytes, is not.
    pin = plane.cache_catalog.get_project_source(str(project["project_id"]), "osm")
    assert pin is not None and pin.content_sha256 == monday_sha256
    retained = plane.cache_catalog.list_retained_artifacts()
    assert [artifact.artifact_kind for artifact in retained] == ["osm_source_pbf"]

    _evict_the_extract(project)
    provider.publish(b"Tuesday's extract")

    second = project["run"]()["osm"]

    # Nothing was downloaded: the URL holds Tuesday's file now.
    assert provider.downloads == 1
    assert second.raw_asset.content_sha256 == monday_sha256
    assert second.raw_asset.metadata_json["raw_evicted"] is True
    assert second.ingestion_run_id == first.ingestion_run_id
    # The same clip, proven by its recorded digests, and the same parse of it.
    first_clip = PreparedOsmAsset.model_validate(
        first.standardized_asset.metadata_json[PREPARED_OSM_METADATA_KEY]
    )
    second_clip = PreparedOsmAsset.model_validate(
        second.standardized_asset.metadata_json[PREPARED_OSM_METADATA_KEY]
    )
    assert second_clip.raw_content_sha256 == monday_sha256
    assert second_clip.content_sha256 != monday_sha256
    assert second_clip == first_clip
    assert second.standardized_asset.path == first.standardized_asset.path
    assert hashlib.sha256(second.standardized_asset.path.read_bytes()).hexdigest() == (
        hashlib.sha256(first.standardized_asset.path.read_bytes()).hexdigest()
    )
    # The street network reads the clip as it did on Monday.
    network_pbf, _ = _network_pbf_from_upstream(
        second,
        raw_sha256=second.raw_asset.content_sha256,
        required_bounds=(7.41, 43.72, 7.43, 43.74),
    )
    assert network_pbf.path == first_clip.path
    pin = plane.cache_catalog.get_project_source(str(project["project_id"]), "osm")
    assert pin is not None and pin.content_sha256 == monday_sha256


def test_with_nothing_of_the_pinned_extract_left_a_rerun_names_the_newer_one(
    pinned_project: dict[str, Any],
) -> None:
    project, provider = pinned_project, pinned_project["provider"]
    project["run"]()
    _evict_the_extract(project)
    # Past the project's retention too: its clip and parse are gone as well.
    prune_stale_project_artifacts(
        project["artifact_root"],
        project["plane"].cache_catalog,
        accessed_before=datetime.now(UTC) + timedelta(hours=1),
    )
    provider.publish(b"Tuesday's extract")

    with pytest.raises(NewerOsmExtractAvailable) as caught:
        project["run"]()

    assert caught.value.error_code == "osm_newer_extract_available"
    assert provider.md5 in str(caught.value)
    # Tuesday's bytes never land under Monday's key.
    assert list(project["cache_dir"].rglob("*.osm.pbf")) == []
