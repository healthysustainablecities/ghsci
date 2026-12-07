from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from multiprocessing import get_context
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.cache import CACHE_MANIFEST_NAME, ArtifactCache
from ghsci.cache.maintenance import (
    _filesystem_bytes,
    collect_shared_cache_garbage,
    enforce_shared_cache_budget,
)
from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.transaction import atomic

pytestmark = pytest.mark.unit


def _process_cache_build(
    catalog: str,
    landing: str,
    marker: str,
    entered,
    release,
    errors,
    force: bool,
    calling,
) -> None:
    try:
        cache = ArtifactCache(Path(catalog))

        def build(staging: Path) -> None:
            with Path(marker).open("a") as stream:
                stream.write("built\n")
            entered.set()
            release.wait(10)
            (staging / "data.bin").write_bytes(b"one")

        calling.set()
        cache.get_or_build(
            Path(landing),
            ["data.bin"],
            build,
            artifact_key="d" * 64,
            artifact_kind="test",
            producer="test",
            producer_version="1",
            force=force,
        )
    except BaseException as exc:  # pragma: no cover - asserted in parent
        errors.put(repr(exc))


def test_manifest_hit_skips_builder_and_records_member_digest(tmp_path: Path) -> None:
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "objects" / "artifact"
    calls = 0

    def build(staging: Path) -> None:
        nonlocal calls
        calls += 1
        (staging / "data.bin").write_bytes(b"payload")

    first = cache.get_or_build(
        landing,
        ["data.bin"],
        build,
        artifact_key="a" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )
    second = cache.get_or_build(
        landing,
        ["data.bin"],
        build,
        artifact_key="a" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )

    assert calls == 1
    assert first.root_path == second.root_path
    assert second.outcome == "hit"
    assert (first.root_path / CACHE_MANIFEST_NAME).is_file()
    assert cache.member_sha256("a" * 64, "data.bin") == (
        "239f59ed55e737c77147cf55ad0c1b030b6d7ee748a7426952f9b852d5a935e5"
    )


def test_size_corruption_is_repaired_on_read(tmp_path: Path) -> None:
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "objects" / "artifact"
    builds = 0

    def build(staging: Path) -> None:
        nonlocal builds
        builds += 1
        (staging / "data.bin").write_bytes(b"healthy")

    kwargs = dict(
        artifact_key="b" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )
    first = cache.get_or_build(landing, ["data.bin"], build, **kwargs)
    (first.root_path / "data.bin").write_bytes(b"broken-and-a-different-size")
    repaired = cache.get_or_build(landing, ["data.bin"], build, **kwargs)

    assert builds == 2
    assert repaired.outcome == "repaired"
    assert repaired.root_path != first.root_path
    assert (repaired.root_path / "data.bin").read_bytes() == b"healthy"


def test_corrupt_active_generation_reactivates_intact_retired_generation(
    tmp_path: Path,
) -> None:
    """Repair may select a generation that is already present in the catalog.

    Re-publishing that immutable generation must reactivate it atomically rather
    than violating the globally unique ``landing_path`` constraint.
    """
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "objects" / "artifact"
    builds = 0

    def build(staging: Path) -> None:
        nonlocal builds
        builds += 1
        (staging / "data.bin").write_bytes(f"payload-{builds}".encode())

    kwargs = dict(
        artifact_key="8" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )
    first = cache.get_or_build(landing, ["data.bin"], build, **kwargs)
    active = cache.get_or_build(landing, ["data.bin"], build, force=True, **kwargs)
    (active.root_path / "data.bin").write_bytes(b"corrupt-and-wrong-size")

    repaired = cache.get_or_build(landing, ["data.bin"], build, **kwargs)

    assert builds == 2
    assert repaired.outcome == "repaired"
    assert repaired.root_path == first.root_path
    assert (repaired.root_path / "data.bin").read_bytes() == b"payload-1"
    assert cache.get_or_build(landing, ["data.bin"], build, **kwargs).outcome == "hit"


def test_intact_generation_with_corrupt_catalog_state_is_reactivated(
    tmp_path: Path,
) -> None:
    """A prior failed validation may leave intact bytes marked corrupt.

    Full orphan verification is allowed to restore that same generation; the
    operation must be idempotent even though its path is already catalogued.
    """
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "objects" / "artifact"
    builds = 0

    def build(staging: Path) -> None:
        nonlocal builds
        builds += 1
        (staging / "data.bin").write_bytes(b"payload")

    kwargs = dict(
        artifact_key="7" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )
    first = cache.get_or_build(landing, ["data.bin"], build, **kwargs)
    cache._repo.mark_artifact_corrupt(  # noqa: SLF001 - fault-injection seam
        "7" * 64, now=datetime.now(UTC)
    )

    repaired = cache.get_or_build(landing, ["data.bin"], build, **kwargs)

    assert builds == 1
    assert repaired.outcome == "repaired"
    assert repaired.root_path == first.root_path
    assert cache.get_or_build(landing, ["data.bin"], build, **kwargs).outcome == "hit"


def test_generation_reactivation_rejects_cross_key_path_collision(
    tmp_path: Path,
) -> None:
    """Idempotent repair must not permit one key to hijack another key's path."""
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "objects" / "artifact"

    def build(staging: Path) -> None:
        (staging / "data.bin").write_bytes(b"payload")

    original_key = "6" * 64
    cache.get_or_build(
        landing,
        ["data.bin"],
        build,
        artifact_key=original_key,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )
    original = cache._repo.get_artifact(original_key)  # noqa: SLF001
    assert original is not None
    colliding = replace(
        original,
        artifact_key="5" * 64,
        generation_id=str(uuid4()),
    )

    with pytest.raises(ValueError, match="cache generation identity collision"):
        cache._repo.publish_artifact(colliding)  # noqa: SLF001

    assert cache._repo.get_artifact("5" * 64) is None  # noqa: SLF001
    assert cache._repo.get_artifact(original_key) == original  # noqa: SLF001


def test_intact_unpublished_generation_is_adopted_not_rebuilt(tmp_path: Path) -> None:
    """A crash between generation rename and catalog publication leaves fully
    staged, manifest-carrying bytes on disk. Adoption re-verifies every member
    sha256 against the generation's own manifest and heals the catalog row
    instead of re-running the (potentially very expensive) build."""
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "objects" / "artifact"
    builds = 0

    def build(staging: Path) -> None:
        nonlocal builds
        builds += 1
        (staging / "data.bin").write_bytes(f"payload-{builds}".encode())

    publish = cache._repo.publish_artifact  # noqa: SLF001 - fault-injection seam

    def crash_before_catalog_commit(record) -> None:
        raise RuntimeError("simulated crash before catalog publication")

    cache._repo.publish_artifact = crash_before_catalog_commit  # type: ignore[method-assign]  # noqa: SLF001
    with pytest.raises(RuntimeError, match="simulated crash"):
        cache.get_or_build(
            landing,
            ["data.bin"],
            build,
            artifact_key="9" * 64,
            artifact_kind="test",
            producer="test",
            producer_version="1",
        )
    cache._repo.publish_artifact = publish  # type: ignore[method-assign]  # noqa: SLF001

    artifact = cache.get_or_build(
        landing,
        ["data.bin"],
        build,
        artifact_key="9" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )

    assert builds == 1
    assert artifact.outcome == "repaired"
    assert (artifact.root_path / "data.bin").read_bytes() == b"payload-1"
    assert (
        len([path for path in landing.iterdir() if not path.name.startswith(".")]) == 1
    )
    # The healed row is a normal catalog row: the next read is a plain hit.
    again = cache.get_or_build(
        landing,
        ["data.bin"],
        build,
        artifact_key="9" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )
    assert builds == 1
    assert again.outcome == "hit"


def test_catalog_reset_rehydrates_payload_without_redownload(tmp_path: Path) -> None:
    """The production incident: control-plane reset recreates ``global.sqlite``
    while Tier-1 payload files survive under ``cache.dir``. The next apply must
    adopt the intact generation instead of re-downloading it."""
    landing = tmp_path / "objects" / "artifact"
    builds = 0

    def build(staging: Path) -> None:
        nonlocal builds
        builds += 1
        (staging / "data.bin").write_bytes(b"expensive-download")

    kwargs = dict(
        artifact_key="c" * 64,
        artifact_kind="osm_source_pbf",
        producer="test",
        producer_version="1",
    )
    first_cache = ArtifactCache(tmp_path / "global.sqlite")
    first = first_cache.get_or_build(landing, ["data.bin"], build, **kwargs)
    first_cache.close()
    (tmp_path / "global.sqlite").unlink()  # the clean-start reset

    fresh_cache = ArtifactCache(tmp_path / "global.sqlite")
    adopted = fresh_cache.get_or_build(landing, ["data.bin"], build, **kwargs)

    assert builds == 1
    assert adopted.outcome == "repaired"
    assert adopted.root_path == first.root_path
    assert [member.content_sha256 for member in adopted.members] == [
        member.content_sha256 for member in first.members
    ]


def test_tampered_orphan_is_rebuilt_not_adopted(tmp_path: Path) -> None:
    """Adoption trusts nothing: a same-size byte flip fails the sha256
    re-verification and the artifact is rebuilt."""
    landing = tmp_path / "objects" / "artifact"
    builds = 0

    def build(staging: Path) -> None:
        nonlocal builds
        builds += 1
        (staging / "data.bin").write_bytes(b"healthy-bytes")

    kwargs = dict(
        artifact_key="e" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )
    first_cache = ArtifactCache(tmp_path / "global.sqlite")
    first = first_cache.get_or_build(landing, ["data.bin"], build, **kwargs)
    (first.root_path / "data.bin").write_bytes(b"TAMPERED-bytes")  # same size
    first_cache.close()
    (tmp_path / "global.sqlite").unlink()

    fresh_cache = ArtifactCache(tmp_path / "global.sqlite")
    rebuilt = fresh_cache.get_or_build(landing, ["data.bin"], build, **kwargs)

    assert builds == 2
    assert (rebuilt.root_path / "data.bin").read_bytes() == b"healthy-bytes"
    assert rebuilt.root_path != first.root_path


def test_force_skips_orphan_adoption(tmp_path: Path) -> None:
    """``force`` means "give me fresh bytes" — never satisfied by adoption."""
    landing = tmp_path / "objects" / "artifact"
    builds = 0

    def build(staging: Path) -> None:
        nonlocal builds
        builds += 1
        (staging / "data.bin").write_bytes(f"payload-{builds}".encode())

    kwargs = dict(
        artifact_key="f" * 64,
        artifact_kind="test",
        producer="test",
        producer_version="1",
    )
    first_cache = ArtifactCache(tmp_path / "global.sqlite")
    first_cache.get_or_build(landing, ["data.bin"], build, **kwargs)
    first_cache.close()
    (tmp_path / "global.sqlite").unlink()

    fresh_cache = ArtifactCache(tmp_path / "global.sqlite")
    forced = fresh_cache.get_or_build(
        landing, ["data.bin"], build, force=True, **kwargs
    )

    assert builds == 2
    assert forced.outcome == "forced"
    assert (forced.root_path / "data.bin").read_bytes() == b"payload-2"


def test_threads_singleflight_one_builder(tmp_path: Path) -> None:
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "objects" / "artifact"
    entered = threading.Event()
    release = threading.Event()
    calls = 0
    errors: list[BaseException] = []

    def build(staging: Path) -> None:
        nonlocal calls
        calls += 1
        entered.set()
        release.wait(5)
        (staging / "data.bin").write_bytes(b"one")

    def run() -> None:
        try:
            cache.get_or_build(
                landing,
                ["data.bin"],
                build,
                artifact_key="c" * 64,
                artifact_kind="test",
                producer="test",
                producer_version="1",
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    first = threading.Thread(target=run)
    second = threading.Thread(target=run)
    first.start()
    assert entered.wait(5)
    second.start()
    release.set()
    first.join(10)
    second.join(10)

    assert errors == []
    assert calls == 1


def test_processes_singleflight_through_sqlite_lease(tmp_path: Path) -> None:
    ctx = get_context("spawn")
    catalog = str(tmp_path / "global.sqlite")
    landing = str(tmp_path / "objects" / "artifact")
    marker = str(tmp_path / "builds.txt")
    entered = ctx.Event()
    release = ctx.Event()
    errors = ctx.Queue()
    first_calling = ctx.Event()
    second_calling = ctx.Event()

    first = ctx.Process(
        target=_process_cache_build,
        args=(catalog, landing, marker, entered, release, errors, False, first_calling),
    )
    second = ctx.Process(
        target=_process_cache_build,
        args=(
            catalog,
            landing,
            marker,
            entered,
            release,
            errors,
            False,
            second_calling,
        ),
    )
    first.start()
    assert entered.wait(10)
    second.start()
    assert second_calling.wait(10)
    time.sleep(0.3)
    release.set()
    first.join(15)
    second.join(15)

    assert first.exitcode == 0
    assert second.exitcode == 0
    assert errors.empty()
    assert Path(marker).read_text().splitlines() == ["built"]


def test_killed_builder_keeps_complete_generation_and_recovers_expired_lease(
    tmp_path: Path,
) -> None:
    """A real process death cannot publish staging over the last complete output."""
    ctx = get_context("spawn")
    catalog = tmp_path / "global.sqlite"
    landing = tmp_path / "objects" / "artifact"
    key = "d" * 64
    cache = ArtifactCache(catalog)

    def build(staging: Path) -> None:
        (staging / "data.bin").write_bytes(b"complete")

    kwargs = dict(
        artifact_key=key, artifact_kind="test", producer="test", producer_version="1"
    )
    first = cache.get_or_build(landing, ["data.bin"], build, **kwargs)
    entered, release, calling = ctx.Event(), ctx.Event(), ctx.Event()
    errors = ctx.Queue()
    child = ctx.Process(
        target=_process_cache_build,
        args=(
            str(catalog),
            str(landing),
            str(tmp_path / "marker"),
            entered,
            release,
            errors,
            True,
            calling,
        ),
    )
    try:
        child.start()
        assert entered.wait(10)
        child.kill()
        child.join(10)
        assert child.exitcode is not None and child.exitcode != 0
        assert cache.lookup(landing, artifact_key=key).root_path == first.root_path
        assert (first.root_path / "data.bin").read_bytes() == b"complete"
        # Exercise the real lease-expiry predicate without a 90-second sleep.
        future = datetime.now(UTC) + timedelta(minutes=3)
        assert cache._repo.acquire_lease(
            key, "recovery", now=future, expires_at=future + timedelta(seconds=90)
        )  # noqa: SLF001
        cache._repo.release_lease(key, "recovery")  # noqa: SLF001
        rebuilt = cache.get_or_build(landing, ["data.bin"], build, force=True, **kwargs)
        assert rebuilt.root_path != first.root_path
        assert (rebuilt.root_path / "data.bin").read_bytes() == b"complete"
    finally:
        if child.is_alive():
            child.kill()
            child.join(10)
        cache.close()
        errors.close()


def test_concurrent_forced_processes_still_coalesce(tmp_path: Path) -> None:
    ctx = get_context("spawn")
    catalog = str(tmp_path / "global.sqlite")
    landing = str(tmp_path / "objects" / "artifact")
    marker = str(tmp_path / "builds.txt")
    entered = ctx.Event()
    release = ctx.Event()
    errors = ctx.Queue()
    first_calling = ctx.Event()
    second_calling = ctx.Event()

    first = ctx.Process(
        target=_process_cache_build,
        args=(catalog, landing, marker, entered, release, errors, True, first_calling),
    )
    second = ctx.Process(
        target=_process_cache_build,
        args=(catalog, landing, marker, entered, release, errors, True, second_calling),
    )
    first.start()
    assert entered.wait(10)
    second.start()
    assert second_calling.wait(10)
    time.sleep(0.5)
    release.set()
    first.join(15)
    second.join(15)

    assert first.exitcode == 0
    assert second.exitcode == 0
    assert errors.empty()
    assert Path(marker).read_text().splitlines() == ["built"]


def test_startup_budget_prunes_oldest_managed_shared_artifact(tmp_path: Path) -> None:
    cache = ArtifactCache(tmp_path / "global.sqlite")
    root = tmp_path / "shared"

    def build(staging: Path) -> None:
        (staging / "data.bin").write_bytes(b"123")

    for key in ("e" * 64, "f" * 64):
        cache.get_or_build(
            root / key,
            ["data.bin"],
            build,
            artifact_key=key,
            artifact_kind="source",
            producer="test",
            producer_version="1",
        )

    # Physical accounting includes each generation's manifest and directory
    # entries, not only the three payload bytes recorded in the catalog — and a
    # directory entry is 96 bytes on APFS against 4096 on ext4. A hard-coded budget
    # therefore encodes the filesystem it was written on: 600 evicts exactly one
    # artifact on macOS and BOTH on Linux, where one artifact alone already exceeds
    # it. Derive the budget from the measured size instead, so "big enough for one,
    # too small for two" holds wherever the suite runs.
    kept = _filesystem_bytes(root / ("f" * 64))
    budget = kept + kept // 2

    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        result = enforce_shared_cache_budget(
            root, plane.cache_catalog, max_bytes=budget
        )
    finally:
        plane.close()

    assert result.bytes_before > budget
    assert 0 < result.bytes_after <= budget
    assert result.artifacts_removed == 1
    assert not (root / ("e" * 64)).exists()
    assert (root / ("f" * 64)).exists()


def test_periodic_gc_reaps_only_old_inactive_and_owned_orphans(tmp_path: Path) -> None:
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "shared" / ("a" * 64)

    def build(staging: Path) -> None:
        (staging / "data.bin").write_bytes(b"payload")

    first = cache.get_or_build(
        landing,
        ["data.bin"],
        build,
        artifact_key="a" * 64,
        artifact_kind="source",
        producer="test",
        producer_version="1",
    )
    current = cache.get_or_build(
        landing,
        ["data.bin"],
        build,
        artifact_key="a" * 64,
        artifact_kind="source",
        producer="test",
        producer_version="1",
        force=True,
    )
    orphan = landing / f".staging_{uuid4()}"
    orphan.mkdir()
    (orphan / "partial").write_bytes(b"partial")
    old = datetime.now(UTC) - timedelta(days=2)
    old_timestamp = old.timestamp()
    orphan.touch()
    import os

    os.utime(orphan, (old_timestamp, old_timestamp))

    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        with plane.unit_of_work():
            plane._con.execute(  # noqa: SLF001 - age a catalog row for retention
                "UPDATE cache_artifact_generations SET retired_at = ? "
                "WHERE generation_id = ?",
                (old.isoformat(), first.generation_id),
            )
        result = collect_shared_cache_garbage(tmp_path / "shared", plane.cache_catalog)
    finally:
        plane.close()
        cache.close()

    assert result.generations_removed == 1
    assert result.orphan_directories_removed == 1
    assert not first.root_path.exists()
    assert current.root_path.exists()


def test_stale_project_artifact_prune_scopes_root_and_honours_access(
    tmp_path: Path,
) -> None:
    """Access-time retention removes only artifacts under the given project
    root whose last access predates the cutoff — the fresh sibling and an
    identically old artifact of another project both survive."""
    from ghsci.cache.maintenance import prune_stale_project_artifacts

    cache = ArtifactCache(tmp_path / "global.sqlite")
    project_root = tmp_path / "artifacts" / "p1"
    other_root = tmp_path / "artifacts" / "p2"

    def build(staging: Path) -> None:
        (staging / "data.bin").write_bytes(b"payload")

    for key, root in (
        ("a" * 64, project_root),
        ("b" * 64, project_root),
        ("c" * 64, other_root),
    ):
        cache.get_or_build(
            root / "osm" / "standardized" / key[:16],
            ["data.bin"],
            build,
            artifact_key=key,
            artifact_kind="osm_standardized_geoparquet",
            producer="test",
            producer_version="1",
        )
    cache.close()

    old = datetime.now(UTC) - timedelta(hours=2)
    cutoff = datetime.now(UTC) - timedelta(hours=1)
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        plane.cache_catalog.touch_artifact("a" * 64, now=old)
        plane.cache_catalog.touch_artifact("c" * 64, now=old)
        result = prune_stale_project_artifacts(
            project_root, plane.cache_catalog, accessed_before=cutoff
        )
        again = prune_stale_project_artifacts(
            project_root, plane.cache_catalog, accessed_before=cutoff
        )
        assert plane.cache_catalog.get_artifact("a" * 64) is None
        assert plane.cache_catalog.get_artifact("b" * 64) is not None
        assert plane.cache_catalog.get_artifact("c" * 64) is not None
    finally:
        plane.close()

    assert result.artifacts_removed == 1
    assert result.bytes_after < result.bytes_before
    # The whole key directory goes, not just the generation inside it.
    assert not (project_root / "osm" / "standardized" / ("a" * 16)).exists()
    assert (project_root / "osm" / "standardized" / ("b" * 16)).exists()
    assert (other_root / "osm" / "standardized" / ("c" * 16)).exists()
    assert again.artifacts_removed == 0


def test_touch_path_marks_rehydrated_artifact_live(tmp_path: Path) -> None:
    """``touch_path`` (the manifest-rehydration access stamp) revives an
    otherwise-stale artifact so retention keeps it; unknown paths report no
    match without side effects."""
    from ghsci.cache.maintenance import prune_stale_project_artifacts

    cache = ArtifactCache(tmp_path / "global.sqlite")
    project_root = tmp_path / "artifacts" / "p1"

    def build(staging: Path) -> None:
        (staging / "data.bin").write_bytes(b"payload")

    built = cache.get_or_build(
        project_root / "osm" / "standardized" / ("a" * 16),
        ["data.bin"],
        build,
        artifact_key="a" * 64,
        artifact_kind="osm_standardized_geoparquet",
        producer="test",
        producer_version="1",
    )

    old = datetime.now(UTC) - timedelta(hours=2)
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        plane.cache_catalog.touch_artifact("a" * 64, now=old)
        # The generation directory is what the rehydrated asset path resolves
        # around (member file's parent).
        assert cache.touch_path(built.root_path) is True
        assert cache.touch_path(project_root / "nowhere") is False
        result = prune_stale_project_artifacts(
            project_root,
            plane.cache_catalog,
            accessed_before=datetime.now(UTC) - timedelta(hours=1),
        )
        assert plane.cache_catalog.get_artifact("a" * 64) is not None
    finally:
        plane.close()
        cache.close()

    assert result.artifacts_removed == 0
    assert built.root_path.exists()


def test_lookup_serves_a_verified_hit_and_never_builds(tmp_path: Path) -> None:
    """``lookup`` is the hit half of ``get_or_build``: a caller with something
    better to do on a miss (reuse what was derived from the artifact) can ask
    without starting a download."""
    cache = ArtifactCache(tmp_path / "global.sqlite")
    landing = tmp_path / "shared" / ("a" * 64)

    def build(staging: Path) -> None:
        (staging / "data.bin").write_bytes(b"payload")

    try:
        assert cache.lookup(landing, artifact_key="a" * 64) is None
        built = cache.get_or_build(
            landing,
            ["data.bin"],
            build,
            artifact_key="a" * 64,
            artifact_kind="test",
            producer="test",
            producer_version="1",
        )
        found = cache.lookup(landing, artifact_key="a" * 64)
        assert found is not None
        assert (found.root_path, found.outcome) == (built.root_path, "hit")

        (built.root_path / "data.bin").write_bytes(b"damaged, longer")
        assert cache.lookup(landing, artifact_key="a" * 64) is None
        # Nothing was rebuilt: the damaged generation is still the only one.
        assert [p.name for p in landing.iterdir()] == [built.root_path.name]
    finally:
        cache.close()


def _project(plane: SqliteControlPlane) -> str:
    project_id = str(uuid4())
    with atomic(plane._con):  # noqa: SLF001 - a bare control-plane project row
        plane._con.execute(  # noqa: SLF001
            "INSERT INTO projects (id, codename, name, created_at) VALUES (?,?,?,?)",
            (project_id, project_id[:8], "P", to_timestamp_text(datetime.now(UTC))),
        )
    return project_id


def test_a_pin_names_its_bytes_and_retains_the_payload_holding_them(
    tmp_path: Path,
) -> None:
    """A project pinned to an extract keeps that extract's raw SHA-256, and the
    catalog lists the cached payload holding those bytes as retained: what an
    off-host archive must keep. The list follows the pins, so a project that
    moves to a newer extract releases the old one."""
    from ghsci.cache.sources import SourceCatalog
    from ghsci.storage.interfaces.cache_catalog import CacheSourceRecord

    catalog_path = tmp_path / "global.sqlite"
    cache = ArtifactCache(catalog_path)
    sources = SourceCatalog(catalog_path)
    plane = SqliteControlPlane(catalog_path)

    def build(staging: Path) -> None:
        (staging / "monaco-latest.osm.pbf").write_bytes(b"pinned extract")

    try:
        extract = cache.get_or_build(
            tmp_path / "cache" / "osm" / ("e" * 64),
            ["monaco-latest.osm.pbf"],
            build,
            artifact_key="e" * 64,
            artifact_kind="osm_source_pbf",
            producer="test",
            producer_version="1",
        )
        raw_sha256 = extract.members[0].content_sha256
        now = datetime.now(UTC)
        plane.cache_catalog.upsert_source(
            CacheSourceRecord(
                id=str(uuid4()),
                provider="osm_extract",
                source_key="selector",
                source_uri="https://x/monaco-latest.osm.pbf",
                selector_fingerprint="selector",
                upstream_validator="0" * 32,
                checked_at=now,
                metadata={},
                created_at=now,
                updated_at=now,
            )
        )
        project, other = _project(plane), _project(plane)
        assert plane.cache_catalog.list_retained_artifacts() == []

        def pin(project_id: str, identity: str, content: str | None) -> None:
            sources.pin_project_source(
                project_id=project_id,
                loader_role="osm",
                provider="osm_extract",
                source_key="selector",
                identity_sha256=identity,
                content_sha256=content,
            )

        pin(project, "monday", raw_sha256)
        retained = plane.cache_catalog.list_retained_artifacts()
        assert [a.artifact_key for a in retained] == ["e" * 64]
        assert (
            sources.pinned_content_sha256(
                provider="osm_extract", identity_sha256="monday"
            )
            == raw_sha256
        )
        # A pin of another project to the same snapshot answers too: an
        # identity names one set of bytes.
        pin(other, "monday", None)
        assert (
            sources.pinned_content_sha256(
                provider="osm_extract", identity_sha256="monday"
            )
            == raw_sha256
        )

        # Re-pinned to the same snapshot without its bytes: they are kept.
        pin(project, "monday", None)
        stored = plane.cache_catalog.get_project_source(project, "osm")
        assert stored is not None and stored.content_sha256 == raw_sha256

        # Moved to a newer snapshot: its bytes are not Monday's.
        pin(project, "tuesday", None)
        stored = plane.cache_catalog.get_project_source(project, "osm")
        assert stored is not None and stored.content_sha256 is None
        assert plane.cache_catalog.list_retained_artifacts() == []

        # The size budget never takes bytes a pin names: the provider replaces
        # the file under the same URL, so they could not be fetched again.
        pin(project, "monday", raw_sha256)
        result = enforce_shared_cache_budget(
            tmp_path / "cache", plane.cache_catalog, max_bytes=0
        )
        assert result.artifacts_removed == 0
        assert plane.cache_catalog.get_artifact("e" * 64) is not None
        assert (extract.root_path / "monaco-latest.osm.pbf").is_file()

        # Once no pin names them, they are ordinary cache again.
        pin(project, "tuesday", None)
        pin(other, "tuesday", None)
        enforce_shared_cache_budget(
            tmp_path / "cache", plane.cache_catalog, max_bytes=0
        )
        assert plane.cache_catalog.get_artifact("e" * 64) is None
    finally:
        plane.close()
        sources.close()
        cache.close()
