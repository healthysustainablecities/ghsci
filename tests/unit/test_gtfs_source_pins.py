"""Each fetched timetable is its own pinned source part: the runner keeps which
copy of each feed a project reads, and one feed that vanished upstream fails
alone, naming itself, while the other pins stay as they were."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest

from ghsci.cache.sources import SourceCatalog
from ghsci.loaders import _download
from ghsci.loaders.builtins._gtfs_fetch import _MOBILITYDB_FEEDS_CSV, GtfsFetchSpec
from ghsci.loaders.builtins.gtfs import GtfsLoader
from ghsci.loaders.pins import SourcePinUnavailable, pinned_sources_for
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.transaction import atomic
from tests.unit.test_source_pins_storage import _project

pytestmark = pytest.mark.unit

_CSV = "\n".join(
    [
        "id,data_type,status,urls.latest",
        "a,gtfs,active,https://x/a/latest.zip",
        "b,gtfs,active,https://x/b/latest.zip",
        "c,gtfs,active,https://x/c/latest.zip",
    ]
)


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_download, "_resolve", lambda host: ["93.184.216.34"])


def _transport(bodies: dict[str, bytes], seen: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url.copy_with(host=request.headers["host"]))
        seen.append(url)
        if url == _MOBILITYDB_FEEDS_CSV:
            return httpx.Response(200, text=_CSV)
        body = bodies[url.split("/")[3]]
        return httpx.Response(200, content=body) if body else httpx.Response(403)

    return httpx.MockTransport(handler)


def _params(cache: Path, *feeds: dict[str, Any]) -> dict[str, Any]:
    return {
        "feature_type_id": "ft",
        "fetch_feeds": list(feeds),
        "fetch_cache_dir": str(cache),
        "representative_date": "20240515",
    }


def _mdb(feed_id: str) -> dict[str, str]:
    return {"provider": "mobilitydatabase", "feed_id": feed_id}


def _resolve(params: dict[str, Any], pinned: Any = None) -> Any:
    return GtfsLoader.resolve_source_with_context(
        params,
        cache_catalog_path=None,
        cache_enabled=True,
        source_update_mode="use_available",
        pinned=pinned or {},
    )


def test_each_feed_has_its_own_pin(tmp_path: Path) -> None:
    """One part per fetched feed, named by the feed and keyed by what is
    configured alone (no file is read); its identity is the file's SHA-256."""
    link = {
        "provider": "url",
        "feed_id": "link-1",
        "url": "https://x/link/gtfs.zip",
    }
    params = _params(tmp_path, _mdb("a"), _mdb("b"), link)

    selectors = GtfsLoader.source_selector(params)
    assert set(selectors) == {"a", "b", "link-1"}
    # Another copy of a feed is another source.
    copy = {**_mdb("a"), "dataset_id": "a-202301010000"}
    (only,) = GtfsLoader.source_selector(_params(tmp_path, copy)).items()
    assert only[0] == "a-202301010000"
    assert only[1] != selectors["a"]

    bodies = {"a": b"PK-a", "b": b"PK-b", "link": b"PK-link"}
    resolved = _resolve(_download_all(params, bodies))
    assert {part: r.source_key for part, r in resolved.items()} == selectors
    for part, body in (("a", b"PK-a"), ("b", b"PK-b"), ("link-1", b"PK-link")):
        digest = hashlib.sha256(body).hexdigest()
        assert resolved[part].identity_sha256 == digest
        assert resolved[part].content_sha256 == digest
    assert resolved["link-1"].metadata == {"replaced_in_place": True}
    # A catalogue's latest copy is replaced upstream too; only a dataset copy,
    # which never changes, is not.
    assert resolved["a"].metadata == {"replaced_in_place": True}
    dated_zip = tmp_path / "dated.zip"
    dated_zip.write_bytes(b"PK-dated")
    copy = {**_mdb("a"), "dataset_id": "a-202301010000"}
    dated = _resolve({**_params(tmp_path, copy), "fetched_paths": [str(dated_zip)]})
    assert dated["a-202301010000"].metadata == {"replaced_in_place": False}


def _download_all(
    params: dict[str, Any],
    bodies: dict[str, bytes],
    seen: list[str] | None = None,
    pinned: Any = None,
) -> dict[str, Any]:
    from ghsci.loaders.builtins import _gtfs_fetch

    real = _gtfs_fetch.fetch_feed
    transport = _transport(bodies, [] if seen is None else seen)

    def fetch(*args: Any, **kwargs: Any) -> Path:
        return real(*args, **{**kwargs, "transport": transport})

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(_gtfs_fetch, "fetch_feed", fetch)
        if pinned is not None:
            GtfsLoader.prefetch_source(params, {}, pinned=pinned)
        return GtfsLoader._download_fetched(params, force_refresh=False)


def test_one_vanished_feed_fails_alone(tmp_path: Path) -> None:
    """Three feeds pinned; the cache is cleared and feed b changed upstream. The
    prefetch and the loader both refuse b by name, keep no copy of it, and the
    project's three pins are as they were."""
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    project = _project(plane)
    plane.close()
    catalog = SourceCatalog(tmp_path / "global.sqlite")
    cache = tmp_path / "cache"
    params = _params(cache, _mdb("a"), _mdb("b"), _mdb("c"))
    bodies = {"a": b"PK-a", "b": b"PK-b", "c": b"PK-c"}

    first = _resolve(_download_all(params, bodies))
    for part, source in first.items():
        catalog.pin_project_source(
            project_id=project,
            loader_role="gtfs",
            source_part=part,
            provider=source.provider,
            source_key=source.source_key,
            identity_sha256=source.identity_sha256,
            content_sha256=source.content_sha256,
            resolved_json=source.model_dump_json(),
        )
    before = catalog.list_project_sources(project, "gtfs")

    shutil.rmtree(cache)
    bodies["b"] = b"PK-b-newer"
    pinned = pinned_sources_for(
        catalog=catalog,
        project_id=project,
        loader_role="gtfs",
        selectors=GtfsLoader.source_selector(params),
        mode="use_available",
    )
    assert set(pinned) == {"a", "b", "c"}

    with pytest.raises(SourcePinUnavailable) as prefetch:
        _download_all(params, bodies, pinned=pinned)
    assert prefetch.value.dataset == "Transit timetable b"
    assert prefetch.value.error_code == "source_pin_unavailable"
    assert not any(p.read_bytes() == b"PK-b-newer" for p in cache.rglob("*.zip"))

    downloaded = _download_all(params, bodies)
    with pytest.raises(SourcePinUnavailable) as loader:
        _resolve(downloaded, pinned)
    assert loader.value.dataset == "Transit timetable b"
    assert catalog.list_project_sources(project, "gtfs") == before
    catalog.close()


def test_prefetch_downloads_the_pinned_copy_once(tmp_path: Path) -> None:
    """The prefetch reads each feed once, refuses a copy that is not the pin, and
    the loader then finds the pinned copy in the cache: nothing is fetched twice."""
    cache = tmp_path / "cache"
    params = _params(cache, _mdb("a"))
    bodies = {"a": b"PK-a"}
    pinned = _resolve(_download_all(params, bodies))
    shutil.rmtree(cache)

    seen: list[str] = []
    _download_all(params, bodies, seen=seen, pinned=pinned)
    assert seen == [_MOBILITYDB_FEEDS_CSV, "https://x/a/latest.zip"]
    again: list[str] = []
    assert _resolve(_download_all(params, bodies, seen=again), pinned) == pinned
    assert again == []


def test_pinned_for_names_gtfs_sources_without_downloading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The orchestrator finds a timetable's pins from its configured params: the
    loader's runtime params (which download every feed) are not resolved for it."""
    from types import SimpleNamespace
    from uuid import uuid4

    from ghsci.orchestration import orchestrator as orchestrator_module
    from ghsci.orchestration.orchestrator import Orchestrator

    monkeypatch.setattr(
        GtfsLoader,
        "resolve_runtime_params",
        classmethod(lambda *a, **k: pytest.fail("downloads before the pin is known")),
    )
    asked: list[dict[str, str]] = []
    monkeypatch.setattr(
        orchestrator_module,
        "pinned_sources_for",
        lambda **kw: asked.append(kw["selectors"]) or {},
    )
    orchestrator = Orchestrator(
        global_backend=SimpleNamespace(),  # type: ignore[arg-type]
        project_backend=object(),  # type: ignore[arg-type]
        project_id=uuid4(),  # type: ignore[arg-type]
        config_snapshot_id=uuid4(),  # type: ignore[arg-type]
        scratch_dir=tmp_path / "scratch",
        code_version="test",
        loader_classes=[],
        indicator_slugs=[],
        sources={},
        cache_dir=tmp_path / "cache",
        cache_catalog_path=tmp_path / "global.sqlite",
        cache_enabled=True,
    )
    params = _params(tmp_path, _mdb("a"))
    assert orchestrator._pinned_for(GtfsLoader, "gtfs", params, {}) == {}  # noqa: SLF001
    assert asked == [GtfsLoader.source_selector(params)]


def test_an_uploaded_feed_is_named_by_its_bytes(tmp_path: Path) -> None:
    """An upload is staged under a new name on every apply: its part is its
    place in the list, its selector and identity its bytes."""
    upload = tmp_path / "staged-1234.zip"
    upload.write_bytes(b"PK-upload")
    params = {
        "feature_type_id": "ft",
        "feed_paths": [str(upload)],
        "representative_date": "20240515",
    }
    digest = hashlib.sha256(b"PK-upload").hexdigest()
    assert GtfsLoader.source_selector(params) == {"upload:0": digest}
    resolved = _resolve(params)
    assert resolved["upload:0"].identity_sha256 == digest
    assert resolved["upload:0"].source_key == digest


def test_a_feed_no_longer_carries_its_sha256() -> None:
    """Which copy is the pin's to say: the settings name the feed only. A draft
    or snapshot saved before still loads, its sha256 and pinned_for ignored."""
    assert "sha256" not in GtfsFetchSpec.model_json_schema()["properties"]
    assert "pinned_for" not in GtfsFetchSpec.model_json_schema()["properties"]
    old = GtfsFetchSpec.model_validate(
        {
            "provider": "mobilitydatabase",
            "feed_id": "tfl",
            "dataset_id": "tfl-202301010000",
            "sha256": "a" * 64,
            "pinned_for": "study_year",
        }
    )
    assert old == GtfsFetchSpec(
        provider="mobilitydatabase", feed_id="tfl", dataset_id="tfl-202301010000"
    )


_LINK = {"provider": "url", "feed_id": "link-1", "url": "https://x/link/gtfs.zip"}


def _owned(plane: SqliteControlPlane, owner: str | None) -> str:
    project = _project(plane)
    with atomic(plane._con):  # noqa: SLF001 - the project's owner
        plane._con.execute(  # noqa: SLF001
            "UPDATE projects SET owner_id = ? WHERE id = ?", (owner, project)
        )
    return project


def _linked(tmp_path: Path, project: str) -> dict[str, Any]:
    return {
        **_params(tmp_path / "cache", _LINK),
        "fetch_cache_catalog_path": str(tmp_path / "global.sqlite"),
        "link_project_id": project,
    }


def _pin(catalog: SourceCatalog, project: str, source: Any) -> None:
    catalog.pin_project_source(
        project_id=project,
        loader_role="gtfs",
        source_part="link-1",
        provider=source.provider,
        source_key=source.source_key,
        identity_sha256=source.identity_sha256,
        content_sha256=source.content_sha256,
        resolved_json=source.model_dump_json(),
    )


def test_a_run_reads_only_its_owners_copy_of_a_link(tmp_path: Path) -> None:
    """Alice pins a link in the shared slot. Bob's first ordinary run of the same
    link (the prefetch, then the loader) is not served Alice's copy and does not
    replace it; each owner's later runs read their own pinned copy, downloading
    nothing."""
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    alice, bob = _owned(plane, "alice"), _owned(plane, "bob")
    plane.close()
    catalog = SourceCatalog(tmp_path / "global.sqlite")
    bodies = {"link": b"PK-alice"}
    mine = _resolve(_download_all(_linked(tmp_path, alice), bodies))["link-1"]
    _pin(catalog, alice, mine)

    bodies["link"] = b"PK-bob"
    seen: list[str] = []
    for pinned in ({}, None):  # the prefetch + the loader, then the loader alone
        theirs = _resolve(
            _download_all(_linked(tmp_path, bob), bodies, seen=seen, pinned=pinned)
        )["link-1"]
        assert theirs.identity_sha256 == hashlib.sha256(b"PK-bob").hexdigest()
    assert seen == ["https://x/link/gtfs.zip"]
    _pin(catalog, bob, theirs)

    again: list[str] = []
    for owner, source in ((alice, mine), (bob, theirs)):
        for pinned in ({"link-1": source}, None):
            params = _download_all(
                _linked(tmp_path, owner), bodies, seen=again, pinned=pinned
            )
            assert _resolve(params, {"link-1": source})["link-1"] == source
    assert again == []
    catalog.close()


def test_whose_copy_moves_no_key(tmp_path: Path) -> None:
    """The project a run reads a link for is out of the reuse key, the settings
    comparison and the selector: no pin or key moves."""
    from ghsci.loaders._ingestion import params_for_key

    linked = _linked(tmp_path, "p-1")
    plain = {k: v for k, v in linked.items() if k != "link_project_id"}
    for source in (False, True):
        assert params_for_key(GtfsLoader, linked, source=source) == (
            params_for_key(GtfsLoader, plain, source=source)
        )
    assert GtfsLoader.source_selector(linked) == GtfsLoader.source_selector(plain)


def test_one_owner_reads_the_shared_copy_of_a_link(tmp_path: Path) -> None:
    """Without sign-in every project has the one owner: a project that has not
    pinned a link another project pins reads the shared copy, downloading
    nothing, as before."""
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    first, second = _owned(plane, None), _owned(plane, None)
    plane.close()
    catalog = SourceCatalog(tmp_path / "global.sqlite")
    bodies = {"link": b"PK-one"}
    pinned = _resolve(_download_all(_linked(tmp_path, first), bodies))["link-1"]
    _pin(catalog, first, pinned)

    bodies["link"] = b"PK-newer"
    seen: list[str] = []
    params = _download_all(_linked(tmp_path, second), bodies, seen=seen, pinned={})
    assert _resolve(params)["link-1"].identity_sha256 == pinned.identity_sha256
    assert seen == []
    catalog.close()


def test_retry_after_refusal_cannot_replace_the_pinned_timetable(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    params = _params(cache, _mdb("a"))
    original = {"a": b"PK-original"}
    pinned = _resolve(_download_all(params, original))
    shutil.rmtree(cache)
    with pytest.raises(_download.DownloadHTTPError) as denied:
        _download_all(params, {"a": b""}, pinned=pinned)
    assert denied.value.status_code == 403
    with pytest.raises(SourcePinUnavailable):
        _download_all(params, {"a": b"PK-new"}, pinned=pinned)
    assert not list(cache.rglob("*.zip"))
    assert _resolve(_download_all(params, original, pinned=pinned), pinned) == pinned
