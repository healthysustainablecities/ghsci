"""Tier 4 — a project pinned to an OSM extract reruns after the cache evicted it.

Geofabrik publishes each region under one URL and replaces the file daily. A
project that ran on Monday is pinned to Monday's extract by its MD5; once the
cache's LRU budget has evicted that extract, the URL serves only Tuesday's. The
rerun must come from what the project already cut from Monday's bytes (the
clipped PBF and the GeoParquet parsed from it), proven by their recorded
digests, and read exactly what the first run read. With nothing of Monday's
left, it must say the pinned extract is no longer available rather than call
it corruption. Another project's update check never moves this one.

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
from ghsci.cache.sources import source_catalog_for
from ghsci.domain import SourceUpdateMode
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins import osm as osm_module
from ghsci.loaders.builtins.network import _network_pbf_from_upstream
from ghsci.loaders.builtins.osm import (
    OsmExtractResolution,
    OsmLoader,
    OsmUpstreamValidator,
)
from ghsci.loaders.builtins.osm import _resolve_auto_extract as _REAL_RESOLVE
from ghsci.loaders.builtins.osm_assets import (
    PREPARED_OSM_METADATA_KEY,
    PreparedOsmAsset,
)
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.pins import SourcePinUnavailable, pinned_sources_for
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

    catalog_path = tmp_path / "control" / "global.sqlite"
    catalog_path.parent.mkdir()
    plane = SqliteControlPlane(catalog_path)
    with duckdb_backend(tmp_path / "db") as db:

        def new_project(
            codename: str,
            aoi: tuple[float, float, float, float] = _AOI,
            osm_params: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            """A project registered with the region and OSM sources, sharing
            the cache and the control plane with every other one."""
            project_id = ProjectId(uuid4())
            with atomic(plane._con):  # noqa: SLF001 - the project row a pin refers to
                plane._con.execute(  # noqa: SLF001
                    "INSERT INTO projects (id, codename, name, created_at) "
                    "VALUES (?,?,?,?)",
                    (
                        str(project_id),
                        codename,
                        codename,
                        to_timestamp_text(datetime.now(UTC)),
                    ),
                )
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

            def run(
                source_update_mode: SourceUpdateMode = "use_available",
            ) -> dict[str, Any]:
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
                    source_update_mode=source_update_mode,
                ).run(
                    [RegionLoader, OsmLoader],
                    sources=sources,
                    params_by_role={
                        "region": {
                            "bounds": {"bbox": aoi},
                            "feature_type_id": str(region_ftype.id),
                        },
                        "osm": {"aoi_bbox": aoi, **(osm_params or {})},
                    },
                )

            return {
                "run": run,
                "backend": backend,
                "project_id": project_id,
                "artifact_root": artifact_root,
            }

        first = new_project("monaco")
        try:
            yield {
                **first,
                "new_project": new_project,
                "provider": provider,
                "plane": plane,
                "monday_sha256": hashlib.sha256(provider.body).hexdigest(),
                "cache_dir": tmp_path / "cache",
                "catalog_path": catalog_path,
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


def test_with_nothing_of_the_pinned_extract_left_the_pin_is_unavailable(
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

    with pytest.raises(SourcePinUnavailable) as caught:
        project["run"]()

    assert caught.value.error_code == "source_pin_unavailable"
    assert caught.value.dataset == "OpenStreetMap extract"
    assert provider.md5 in str(caught.value)
    # Tuesday's bytes never land under Monday's key.
    assert list(project["cache_dir"].rglob("*.osm.pbf")) == []


def test_a_pin_the_backfill_could_not_fill_reruns_from_its_clip(
    pinned_project: dict[str, Any],
) -> None:
    """A pin from before 0013 whose resolver row another project's update check
    moved on: it keeps its own identity and bytes, so the run reads the clip cut
    from them; with no clip either, it fails naming the extract."""
    from ghsci.storage.sqlite.repositories.cache_catalog import backfill_osm_pins

    project, provider, plane = (
        pinned_project,
        pinned_project["provider"],
        pinned_project["plane"],
    )
    project["run"]()
    con = plane._con  # noqa: SLF001 - the pre-0013 rows, written by hand
    with atomic(con):
        con.execute("UPDATE cache_project_sources SET resolved_json = NULL")
        con.execute("UPDATE cache_sources SET upstream_validator = ?", ("f" * 32,))
    provider.publish(b"Tuesday's extract")
    assert backfill_osm_pins(con) == 1
    _evict_the_extract(project)

    second = project["run"]()["osm"]
    assert provider.downloads == 1
    assert second.raw_asset.content_sha256 == project["monday_sha256"]
    assert second.raw_asset.metadata_json["raw_evicted"] is True

    prune_stale_project_artifacts(
        project["artifact_root"],
        plane.cache_catalog,
        accessed_before=datetime.now(UTC) + timedelta(hours=1),
    )
    with pytest.raises(SourcePinUnavailable) as caught:
        project["run"]()
    assert caught.value.dataset == "OpenStreetMap extract"
    assert provider.downloads == 1


def _write_tuesday(path: Path) -> None:
    """Tuesday's extract: a valid PBF, other bytes than Monday's."""
    path.parent.mkdir(parents=True, exist_ok=True)
    write_tiny_pbf(path)


def test_another_projects_update_does_not_move_this_project(
    pinned_project: dict[str, Any], tmp_path: Path
) -> None:
    project, provider = pinned_project, pinned_project["provider"]
    first = project["run"]()["osm"]
    assert first.raw_asset.content_sha256 == project["monday_sha256"]

    tuesday = tmp_path / "tuesday" / "monaco-latest.osm.pbf"
    _write_tuesday(tuesday)
    provider.publish(tuesday.read_bytes())
    other = project["new_project"]("other")
    moved = other["run"]("check_for_updates")["osm"]
    assert (
        moved.raw_asset.content_sha256
        == hashlib.sha256(tuesday.read_bytes()).hexdigest()
    )
    downloads = provider.downloads

    again = project["run"]()["osm"]

    assert again.raw_asset.content_sha256 == project["monday_sha256"]
    assert again.ingestion_run_id == first.ingestion_run_id
    assert provider.downloads == downloads
    pin = project["plane"].cache_catalog.get_project_source(
        str(project["project_id"]), "osm"
    )
    assert pin is not None and pin.content_sha256 == project["monday_sha256"]


def test_prefetch_downloads_the_pinned_extract_not_the_newer_one(
    pinned_project: dict[str, Any], tmp_path: Path
) -> None:
    project, provider = pinned_project, pinned_project["provider"]
    project["run"]()
    tuesday = tmp_path / "tuesday" / "monaco-latest.osm.pbf"
    _write_tuesday(tuesday)
    provider.publish(tuesday.read_bytes())
    project["new_project"]("other")["run"]("check_for_updates")
    downloads = provider.downloads
    params = {"aoi_bbox": _AOI}
    catalog = source_catalog_for(str(project["catalog_path"].resolve()))

    pinned = pinned_sources_for(
        catalog=catalog,
        project_id=str(project["project_id"]),
        loader_role="osm",
        selectors=OsmLoader.source_selector(params),
        mode="use_available",
    )
    landed: list[Any] = []
    real_land = osm_module._land_osm_extract

    def recording_land(resolved: Any, **kwargs: Any) -> Any:
        landed.append(resolved)
        return real_land(resolved, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(osm_module, "_land_osm_extract", recording_land)
        OsmLoader.prefetch_source(
            params,
            {},
            cache_dir=project["cache_dir"],
            cache_catalog_path=project["catalog_path"],
            cache_enabled=True,
            pinned=pinned,
        )

    # Monday's extract, still cached: landed as a hit, nothing downloaded.
    assert [r.identity_sha256 for r in landed] == [pinned[""].identity_sha256]
    assert (
        landed[0].validator_value
        == hashlib.md5(  # noqa: S324
            (tmp_path / "monday" / "monaco-latest.osm.pbf").read_bytes()
        ).hexdigest()
    )
    assert provider.downloads == downloads


def test_the_orchestrators_download_step_hands_prefetch_the_pin(
    pinned_project: dict[str, Any], tmp_path: Path
) -> None:
    """The real download step, not a hand-built pin: it looks the project's pin
    up itself, so prefetch lands Monday's extract while the shared selection
    names Tuesday's."""
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from ghsci.orchestration.orchestrator import Orchestrator
    from ghsci.storage.ids import TaskId

    project, provider = pinned_project, pinned_project["provider"]
    project["run"]()
    pin = project["plane"].cache_catalog.get_project_source(
        str(project["project_id"]), "osm"
    )
    tuesday = tmp_path / "tuesday" / "monaco-latest.osm.pbf"
    _write_tuesday(tuesday)
    provider.publish(tuesday.read_bytes())
    project["new_project"]("other")["run"]("check_for_updates")
    downloads = provider.downloads
    orchestrator = Orchestrator(
        global_backend=SimpleNamespace(  # type: ignore[arg-type]
            task=SimpleNamespace(
                transition_ready=lambda _ids: None,
                mark_task_running=lambda _tid, **_kw: None,
                complete_task=lambda tid, **_kw: SimpleNamespace(node_ref=str(tid)),
            )
        ),
        project_backend=object(),  # type: ignore[arg-type]
        project_id=project["project_id"],
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scratch_dir=tmp_path / "scratch-orchestrator",
        code_version="test",
        loader_classes=[],
        indicator_slugs=[],
        sources={},
        cache_dir=project["cache_dir"],
        cache_catalog_path=project["catalog_path"],
        cache_enabled=True,
    )
    landed: list[Any] = []
    real_land = osm_module._land_osm_extract

    def recording_land(resolved: Any, **kwargs: Any) -> Any:
        landed.append(resolved)
        return real_land(resolved, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(osm_module, "_land_osm_extract", recording_land)
        with ThreadPoolExecutor(1) as pool:
            outcome = pool.submit(
                orchestrator._run_download,  # noqa: SLF001
                RunId(uuid4()),
                OsmLoader,
                TaskId(uuid4()),
                {"aoi_bbox": _AOI},
                {},
            ).result()

    assert outcome == "succeeded"
    assert pin is not None
    assert [r.identity_sha256 for r in landed] == [pin.identity_sha256]
    assert provider.downloads == downloads


def _clear_downloads(project: dict[str, Any]) -> None:
    """The Maintenance "Clear downloads" action, on this test's cache."""
    from types import SimpleNamespace

    from ghsci.api import maintenance_service

    maintenance_service.clear_downloads(
        SimpleNamespace(cache=SimpleNamespace(dir=str(project["cache_dir"]))),  # type: ignore[arg-type]
        catalog=project["plane"].cache_catalog,
    )
    assert list(project["cache_dir"].rglob("*.osm.pbf")) == []


def test_after_clear_downloads_osm_reruns_from_its_clip_or_fails_closed(
    pinned_project: dict[str, Any],
) -> None:
    """Clearing downloads keeps the pin: the rerun reads the project's kept
    clip, or, with that gone too, fails; it never moves to a newer extract."""
    project, provider = pinned_project, pinned_project["provider"]
    plane = project["plane"]
    first = project["run"]()["osm"]
    monday_sha256 = project["monday_sha256"]

    _clear_downloads(project)
    provider.publish(b"Tuesday's extract")

    pin = plane.cache_catalog.get_project_source(str(project["project_id"]), "osm")
    assert pin is not None and pin.content_sha256 == monday_sha256
    second = project["run"]()["osm"]
    assert provider.downloads == 1
    assert second.raw_asset.content_sha256 == monday_sha256
    assert second.ingestion_run_id == first.ingestion_run_id

    # Past the project's retention too: nothing of Monday's is left.
    prune_stale_project_artifacts(
        project["artifact_root"],
        plane.cache_catalog,
        accessed_before=datetime.now(UTC) + timedelta(hours=1),
    )
    with pytest.raises(SourcePinUnavailable) as caught:
        project["run"]()
    assert caught.value.error_code == "source_pin_unavailable"
    assert list(project["cache_dir"].rglob("*.osm.pbf")) == []


def test_a_new_project_after_clear_downloads_resolves_its_extract_afresh(
    pinned_project: dict[str, Any], tmp_path: Path
) -> None:
    """The shared memo of the extract Monday's project read says nothing of a
    project with no pin: once its payload is cleared and the upstream has moved
    on, that project resolves the current extract and is pinned to it. The
    project pinned to Monday's keeps its behaviour."""
    project, provider = pinned_project, pinned_project["provider"]
    project["run"]()
    _clear_downloads(project)
    tuesday = tmp_path / "tuesday" / "monaco-latest.osm.pbf"
    _write_tuesday(tuesday)
    provider.publish(tuesday.read_bytes())

    fresh = project["new_project"]("fresh")
    result = fresh["run"]()["osm"]

    tuesday_sha256 = hashlib.sha256(tuesday.read_bytes()).hexdigest()
    assert result.raw_asset.content_sha256 == tuesday_sha256
    pin = project["plane"].cache_catalog.get_project_source(
        str(fresh["project_id"]), "osm"
    )
    assert pin is not None and pin.content_sha256 == tuesday_sha256
    # Monday's project still reads its clip.
    again = project["run"]()["osm"]
    assert again.raw_asset.content_sha256 == project["monday_sha256"]


# --- Reuse of a recent cached extract by a nearby project -------------------
#
# A second project whose AOI resolves to the same extract (Chivasso, then a
# town next to it: both Geofabrik nord-ovest) used to download the whole region
# again, because Geofabrik republishes it daily and the cache key carries the
# MD5. Within ``reuse_cached_extract_max_age_days`` it now reads the snapshot
# already on disk. These tests drive the REAL ``_resolve_auto_extract`` (only
# osmfinder's index and the provider are faked), so the coverage gates and the
# reuse rule run exactly as in production.

_NEARBY_AOI = (7.405, 43.705, 7.455, 43.765)  # differs from _AOI, same extract


@pytest.fixture
def real_resolver(
    pinned_project: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    from types import SimpleNamespace

    import osmfinder
    import shapely.geometry

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _REAL_RESOLVE)
    extract = SimpleNamespace(
        id="Geofabrik_monaco",
        url=_URL,
        geometry=shapely.geometry.box(7.0, 43.0, 8.0, 44.0),
    )
    monkeypatch.setattr(
        osmfinder,
        "find_extracts_by_geometry",
        lambda *_a, **_k: SimpleNamespace(extracts=[extract]),
    )
    return pinned_project


def _pin(project: dict[str, Any], other: dict[str, Any]) -> Any:
    return project["plane"].cache_catalog.get_project_source(
        str(other["project_id"]), "osm"
    )


def _publish_tuesday(project: dict[str, Any], tmp_path: Path) -> str:
    tuesday = tmp_path / "tuesday" / "monaco-latest.osm.pbf"
    _write_tuesday(tuesday)
    project["provider"].publish(tuesday.read_bytes())
    return hashlib.sha256(tuesday.read_bytes()).hexdigest()


def _age_cached_extracts(project: dict[str, Any], days: float) -> None:
    con = project["plane"]._con  # noqa: SLF001 - backdate the download
    when = to_timestamp_text(datetime.now(UTC) - timedelta(days=days))
    with atomic(con):
        con.execute(
            "UPDATE cache_artifact_generations SET created_at = ? "
            "WHERE generation_id IN (SELECT active_generation_id FROM "
            "cache_artifacts WHERE artifact_kind = 'osm_source_pbf')",
            (when,),
        )


def test_a_nearby_project_reuses_a_recent_cached_extract(
    real_resolver: dict[str, Any], tmp_path: Path
) -> None:
    project, provider = real_resolver, real_resolver["provider"]
    project["run"]()
    assert provider.downloads == 1
    _publish_tuesday(project, tmp_path)
    _age_cached_extracts(project, days=14)

    nearby = project["new_project"]("nearby", aoi=_NEARBY_AOI)
    result = nearby["run"]()["osm"]

    assert provider.downloads == 1
    assert result.raw_asset.content_sha256 == project["monday_sha256"]
    first_pin, nearby_pin = _pin(project, project), _pin(project, nearby)
    assert nearby_pin.identity_sha256 == first_pin.identity_sha256
    assert nearby_pin.content_sha256 == project["monday_sha256"]
    # Its clip is cut to its own AOI, not the first project's.
    clip = PreparedOsmAsset.model_validate(
        result.standardized_asset.metadata_json[PREPARED_OSM_METADATA_KEY]
    )
    assert tuple(clip.requested_bounds) == _NEARBY_AOI
    # A rerun stays on the same snapshot with no network; so does prefetch.
    again = nearby["run"]()["osm"]
    assert again.ingestion_run_id == result.ingestion_run_id
    OsmLoader.prefetch_source(
        {"aoi_bbox": _NEARBY_AOI},
        {},
        cache_dir=project["cache_dir"],
        cache_catalog_path=project["catalog_path"],
        cache_enabled=True,
        pinned={},
    )
    assert provider.downloads == 1
    # The project can still see that a newer snapshot exists.
    assert OsmLoader.source_changed(
        nearby_pin,
        cache_catalog_path=project["catalog_path"],
        cache_enabled=True,
    )


def test_a_cached_extract_older_than_the_limit_is_not_reused(
    real_resolver: dict[str, Any], tmp_path: Path
) -> None:
    project, provider = real_resolver, real_resolver["provider"]
    project["run"]()
    tuesday_sha256 = _publish_tuesday(project, tmp_path)
    _age_cached_extracts(project, days=16)

    nearby = project["new_project"]("nearby", aoi=_NEARBY_AOI)
    result = nearby["run"]()["osm"]

    assert provider.downloads == 2
    assert result.raw_asset.content_sha256 == tuesday_sha256
    assert _pin(project, nearby).content_sha256 == tuesday_sha256


@pytest.mark.parametrize(
    ("osm_params", "mode"),
    [
        ({"reuse_cached_extract_max_age_days": 0}, "use_available"),
        ({"reuse_cached_extract_max_age_days": 3}, "use_available"),
        ({}, "check_for_updates"),
        ({}, "force_redownload"),
    ],
)
def test_reuse_is_off_when_disabled_too_young_or_updating(
    real_resolver: dict[str, Any],
    tmp_path: Path,
    osm_params: dict[str, Any],
    mode: SourceUpdateMode,
) -> None:
    project, provider = real_resolver, real_resolver["provider"]
    project["run"]()
    tuesday_sha256 = _publish_tuesday(project, tmp_path)
    _age_cached_extracts(project, days=5)

    nearby = project["new_project"]("nearby", aoi=_NEARBY_AOI, osm_params=osm_params)
    result = nearby["run"](mode)["osm"]

    assert provider.downloads == 2
    assert result.raw_asset.content_sha256 == tuesday_sha256


def test_an_unpinned_cached_extract_is_not_reused(
    real_resolver: dict[str, Any], tmp_path: Path
) -> None:
    """Only bytes a pin keeps are reused: an unpinned download can be evicted
    before the fetch, when the provider no longer serves that snapshot."""
    project, provider = real_resolver, real_resolver["provider"]
    project["run"]()
    project["plane"].cache_catalog.drop_project_source(
        str(project["project_id"]), "osm", ""
    )
    assert project["plane"].cache_catalog.list_retained_artifacts() == []
    tuesday_sha256 = _publish_tuesday(project, tmp_path)

    nearby = project["new_project"]("nearby", aoi=_NEARBY_AOI)
    result = nearby["run"]()["osm"]

    assert provider.downloads == 2
    assert result.raw_asset.content_sha256 == tuesday_sha256


def test_a_damaged_cached_extract_is_not_reused(
    real_resolver: dict[str, Any], tmp_path: Path
) -> None:
    project, provider = real_resolver, real_resolver["provider"]
    project["run"]()
    for pbf in project["cache_dir"].rglob("monaco-latest.osm.pbf"):
        pbf.write_bytes(b"damaged")
    tuesday_sha256 = _publish_tuesday(project, tmp_path)

    nearby = project["new_project"]("nearby", aoi=_NEARBY_AOI)
    result = nearby["run"]()["osm"]

    assert provider.downloads == 2
    assert result.raw_asset.content_sha256 == tuesday_sha256
