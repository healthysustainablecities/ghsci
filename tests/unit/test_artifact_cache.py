"""Tier 2 — the shared durable artifact cache (``loaders/_artifact_cache.py``).

Covers the primitive every loader's caching now routes through: stable
fingerprints, the build-once ``get_or_build`` hit/miss/force semantics, atomic
promotion, multi-member artifacts, and the scratch fallback when a durable root
is absent.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders import _artifact_cache as ac
from ghsci.loaders.types import LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)


@pytest.mark.unit
def test_fingerprint_is_stable_and_order_insensitive_for_dicts() -> None:
    a = ac.fingerprint("osm", {"x": 1, "y": 2})
    b = ac.fingerprint("osm", {"y": 2, "x": 1})  # dict key order flipped
    assert a == b
    assert len(a) == 64
    # A changed input changes the fingerprint.
    assert ac.fingerprint("osm", {"x": 1, "y": 3}) != a
    # Non-JSON types (Path, tuple) round-trip via default=str.
    assert ac.fingerprint(Path("/a"), (1, 2)) == ac.fingerprint(Path("/a"), (1, 2))


@pytest.mark.unit
def test_get_or_build_miss_then_hit(tmp_path: Path) -> None:
    landing = tmp_path / "ns" / "key"
    calls: list[Path] = []

    def _build(staging: Path) -> None:
        calls.append(staging)
        (staging / "a.txt").write_text("hello")

    # MISS — build runs once and the member lands.
    out1 = ac.get_or_build(landing, ["a.txt"], _build)
    assert out1 == landing
    assert (landing / "a.txt").read_text() == "hello"
    assert len(calls) == 1

    # HIT — build is NOT called again.
    out2 = ac.get_or_build(landing, ["a.txt"], _build)
    assert out2 == landing
    assert len(calls) == 1


@pytest.mark.unit
def test_get_or_build_force_rebuilds(tmp_path: Path) -> None:
    landing = tmp_path / "ns" / "key"
    n = {"i": 0}

    def _build(staging: Path) -> None:
        n["i"] += 1
        (staging / "a.txt").write_text(str(n["i"]))

    ac.get_or_build(landing, ["a.txt"], _build)
    assert (landing / "a.txt").read_text() == "1"
    # force=True rebuilds even though the member exists.
    ac.get_or_build(landing, ["a.txt"], _build, force=True)
    assert n["i"] == 2
    assert (landing / "a.txt").read_text() == "2"


@pytest.mark.unit
def test_get_or_build_multi_member_all_required(tmp_path: Path) -> None:
    landing = tmp_path / "ns" / "key"
    calls = {"n": 0}

    def _build(staging: Path) -> None:
        calls["n"] += 1
        (staging / "nodes.parquet").write_text("n")
        (staging / "edges.parquet").write_text("e")

    ac.get_or_build(landing, ["nodes.parquet", "edges.parquet"], _build)
    assert calls["n"] == 1
    # Both members present → hit.
    ac.get_or_build(landing, ["nodes.parquet", "edges.parquet"], _build)
    assert calls["n"] == 1
    # If one member is missing, it's a miss (rebuild).
    (landing / "edges.parquet").unlink()
    ac.get_or_build(landing, ["nodes.parquet", "edges.parquet"], _build)
    assert calls["n"] == 2


@pytest.mark.unit
def test_get_or_build_failed_build_promotes_nothing(tmp_path: Path) -> None:
    landing = tmp_path / "ns" / "key"

    def _bad(staging: Path) -> None:
        (staging / "partial.txt").write_text("x")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        ac.get_or_build(landing, ["partial.txt"], _bad)
    # No landing promoted, no staging left behind.
    assert not landing.exists()
    assert list((tmp_path / "ns").glob(".staging_*")) == []


@pytest.mark.unit
def test_two_builders_of_one_tier1_key_do_not_destroy_each_other(
    tmp_path: Path,
) -> None:
    """Tier 1 is CROSS-project: ``cache_dir/population/<country+year>`` is the
    same landing for every project in that region, and two projects can apply
    at once (``find_active_workflow`` is scoped per project). Two builders of
    one key must not share a staging directory — the second one's ``rmtree``
    would delete the first's half-built artifact out from under it, failing an
    apply with a spurious ``FileNotFoundError`` about a file it just wrote.
    """
    import threading

    landing = tmp_path / "population" / "esp-2020"
    entered = threading.Event()
    release = threading.Event()
    failures: list[BaseException] = []

    def _slow(staging: Path) -> None:
        entered.set()
        release.wait(10)
        (staging / "raster.tif").write_bytes(b"first")

    def _fast(staging: Path) -> None:
        (staging / "raster.tif").write_bytes(b"second")

    def _run_slow() -> None:
        try:
            ac.get_or_build(landing, ["raster.tif"], _slow)
        except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
            failures.append(exc)

    first = threading.Thread(target=_run_slow)
    first.start()
    assert entered.wait(10), "the slow builder never started"
    # The second builder — a different project's apply — runs to completion
    # while the first is still inside its build.
    ac.get_or_build(landing, ["raster.tif"], _fast)
    release.set()
    first.join(10)

    assert not failures, f"the concurrent builder was destroyed: {failures}"
    assert (landing / "raster.tif").exists()


@pytest.mark.unit
def test_get_or_build_missing_member_after_build_raises(tmp_path: Path) -> None:
    landing = tmp_path / "ns" / "key"

    def _build(staging: Path) -> None:
        (staging / "other.txt").write_text("x")  # not the declared member

    with pytest.raises(FileNotFoundError, match="expected member"):
        ac.get_or_build(landing, ["a.txt"], _build)
    assert not landing.exists()


def _ctx(
    tmp_path: Path,
    *,
    artifact_dir: Path | None,
    cache_dir: Path | None,
    cache_catalog_path: Path | None = None,
) -> LoaderContext:
    role = tmp_path / "scratch" / "role"
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        raw_dir=role / "raw",
        standardized_dir=role / "standardized",
        work_dir=role / "work",
        artifact_dir=artifact_dir,
        cache_dir=cache_dir,
        cache_catalog_path=cache_catalog_path,
        params={},
        started_at=datetime.now(UTC),
    )


@pytest.mark.unit
def test_durable_base_tier1_uses_cache_dir_else_scratch(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    ctx = _ctx(tmp_path, artifact_dir=None, cache_dir=cache)
    assert ac.durable_base(ctx, "osm", tier=1) == cache / "osm"

    # No cache_dir → Tier-1 falls back to the per-run scratch raw_dir.
    ctx_no_cache = _ctx(tmp_path, artifact_dir=None, cache_dir=None)
    assert ac.durable_base(ctx_no_cache, "osm", tier=1) == ctx_no_cache.raw_dir / "osm"


@pytest.mark.unit
def test_durable_base_tier2_uses_artifact_dir_else_scratch(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    ctx = _ctx(tmp_path, artifact_dir=artifacts, cache_dir=None)
    assert ac.durable_base(ctx, "graph", tier=2) == artifacts / "graph"

    ctx_no_art = _ctx(tmp_path, artifact_dir=None, cache_dir=None)
    assert (
        ac.durable_base(ctx_no_art, "graph", tier=2)
        == ctx_no_art.standardized_dir / "graph"
    )


def _payload(staging: Path) -> None:
    (staging / "data.bin").write_bytes(b"identical-content")


@pytest.mark.unit
def test_tier2_catalog_identity_is_project_scoped(tmp_path: Path) -> None:
    """Two projects with an identical content key keep separate catalog rows
    for their Tier-2 landings — no corrupt/rebuild ping-pong, no orphaned
    directory. Regression: one shared row used to repoint to whichever project
    built last, orphaning the other's directory."""
    from ghsci.storage.sqlite.backend import SqliteControlPlane

    catalog = tmp_path / "global.sqlite"
    key = ac.fingerprint("same-inputs")

    def _tier2(ctx: LoaderContext) -> ac.CacheBuildResult:
        assert ctx.artifact_dir is not None
        return ac.get_or_build_cached(
            ctx,
            ctx.artifact_dir / "standardized" / key[:16],
            ["data.bin"],
            _payload,
            artifact_key=key,
            artifact_kind="osm_standardized_geoparquet",
            producer="test",
            producer_version="1",
        )

    ctx_a = _ctx(
        tmp_path,
        artifact_dir=tmp_path / "artifacts" / "a" / "osm",
        cache_dir=None,
        cache_catalog_path=catalog,
    )
    ctx_b = _ctx(
        tmp_path,
        artifact_dir=tmp_path / "artifacts" / "b" / "osm",
        cache_dir=None,
        cache_catalog_path=catalog,
    )

    first_a = _tier2(ctx_a)
    first_b = _tier2(ctx_b)
    # The ping-pong regression gate: after B built, A must still be a clean
    # HIT on its own landing (pre-fix: B's build marked A's row corrupt and
    # repointed it, so this came back rebuilt and B's directory was orphaned).
    again_a = _tier2(ctx_a)
    again_b = _tier2(ctx_b)

    assert (first_a.outcome, first_b.outcome) == ("built", "built")
    assert (again_a.outcome, again_b.outcome) == ("hit", "hit")
    assert again_a.root_path != again_b.root_path
    assert again_a.root_path.exists() and again_b.root_path.exists()
    plane = SqliteControlPlane(catalog)
    try:
        rows = plane.cache_catalog.list_artifacts()
        assert len(rows) == 2
        # Neither row is addressed by the raw content key any more.
        assert plane.cache_catalog.get_artifact(key) is None
    finally:
        plane.close()


@pytest.mark.unit
def test_tier1_catalog_identity_stays_shared_across_projects(
    tmp_path: Path,
) -> None:
    """Tier-1 landings (shared cache root) keep the unscoped key: the second
    project's request is a HIT on the first project's row — sharing source
    bytes across projects is the point of Tier 1."""
    from ghsci.storage.sqlite.backend import SqliteControlPlane

    catalog = tmp_path / "global.sqlite"
    cache_dir = tmp_path / "cache"
    key = ac.fingerprint("same-extract")

    def _tier1(ctx: LoaderContext) -> ac.CacheBuildResult:
        return ac.get_or_build_cached(
            ctx,
            cache_dir / "osm" / key,
            ["data.bin"],
            _payload,
            artifact_key=key,
            artifact_kind="osm_source_pbf",
            producer="test",
            producer_version="1",
        )

    ctx_a = _ctx(
        tmp_path,
        artifact_dir=tmp_path / "artifacts" / "a" / "osm",
        cache_dir=cache_dir,
        cache_catalog_path=catalog,
    )
    ctx_b = _ctx(
        tmp_path,
        artifact_dir=tmp_path / "artifacts" / "b" / "osm",
        cache_dir=cache_dir,
        cache_catalog_path=catalog,
    )

    first = _tier1(ctx_a)
    second = _tier1(ctx_b)

    assert first.outcome == "built"
    assert second.outcome == "hit"
    assert second.root_path == first.root_path
    plane = SqliteControlPlane(catalog)
    try:
        assert len(plane.cache_catalog.list_artifacts()) == 1
        assert plane.cache_catalog.get_artifact(key) is not None
    finally:
        plane.close()


def _kept(tmp_path: Path, read: Any, **kw: Any) -> list[float]:
    args: dict[str, Any] = {
        "cache_dir": tmp_path / "kept",
        "catalog_path": tmp_path / "catalog.sqlite",
        "cache_enabled": True,
        "key": "k" * 64,
        "kind": "test_values",
        "member": "values.json",
        "producer": "tests",
        "version": "1",
        "input_manifest": {"v": 1},
        "read": read,
        "count": 2,
    } | kw
    return ac.kept_values(**args)


def _counting(values: list[float]) -> tuple[list[int], Any]:
    calls: list[int] = []

    def read() -> list[float]:
        calls.append(1)
        return values

    return calls, read


@pytest.mark.unit
def test_kept_values_read_once(tmp_path: Path) -> None:
    calls, read = _counting([1.0, 2.0])
    assert _kept(tmp_path, read) == _kept(tmp_path, read) == [1.0, 2.0]
    assert len(calls) == 1


@pytest.mark.unit
def test_kept_values_cache_off_writes_nothing(tmp_path: Path) -> None:
    calls, read = _counting([1.0, 2.0])
    _kept(tmp_path, read, cache_enabled=False)
    _kept(tmp_path, read, cache_enabled=False)
    assert len(calls) == 2
    assert not (tmp_path / "kept").exists()


@pytest.mark.unit
def test_kept_values_no_cache_dir_reads_each_time(tmp_path: Path) -> None:
    calls, read = _counting([1.0, 2.0])
    _kept(tmp_path, read, cache_dir=None)
    _kept(tmp_path, read, cache_dir=None)
    assert len(calls) == 2


@pytest.mark.unit
def test_a_damaged_kept_file_is_read_again(tmp_path: Path) -> None:
    calls, read = _counting([1.0, 2.0])
    _kept(tmp_path, read)
    (kept,) = (tmp_path / "kept").rglob("values.json")
    kept.write_text("{not json")
    assert _kept(tmp_path, read) == [1.0, 2.0]
    assert len(calls) == 2


@pytest.mark.unit
def test_a_failing_read_is_not_retried(tmp_path: Path) -> None:
    calls: list[int] = []

    def read() -> list[float]:
        calls.append(1)
        raise ValueError("an empty month")

    with pytest.raises(ValueError, match="an empty month"):
        _kept(tmp_path, read)
    assert len(calls) == 1


@pytest.mark.unit
def test_kept_values_refuse_the_wrong_count(tmp_path: Path) -> None:
    _, read = _counting([1.0, 2.0, 3.0])
    with pytest.raises(ValueError, match="test_values: 3 values, not 2"):
        _kept(tmp_path, read)
