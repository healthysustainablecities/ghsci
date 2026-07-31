"""The asset store is an integrity boundary, so these lean on the failure modes.

Vite filenames are content-derived but their hash is truncated and not
cryptographic, so a name proves nothing. Every check that matters here is about
what happens when a name and its bytes disagree, when a walk is incomplete, or
when garbage collection is asked to delete something still in use.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from ghsci.tools.frontend_assets import (
    ALGORITHM,
    AssetError,
    build_manifest,
    collect,
    publish,
    verify_build,
    verify_store,
)

_CHUNK = "_app/immutable/chunks/app.Abc123.js"
_ENTRY = "_app/immutable/entry/start.Def456.js"


def _build(root: Path, *, chunk_body: str = "export const a = 1;") -> Path:
    build = root / "build"
    (build / "_app/immutable/chunks").mkdir(parents=True)
    (build / "_app/immutable/entry").mkdir(parents=True)
    (build / "index.html").write_text("<!doctype html>shell")
    (build / "favicon.svg").write_text("<svg/>")
    (build / _CHUNK).write_text(chunk_body)
    (build / f"{_CHUNK}.gz").write_bytes(b"\x1f\x8b fake gzip")
    (build / f"{_CHUNK}.br").write_bytes(b"fake brotli")
    (build / _ENTRY).write_text("export const b = 2;")
    return build


def _manifest_file(
    root: Path, build: Path, name: str = "release-manifest.json"
) -> Path:
    path = root / name
    path.write_text(json.dumps({"frontend": build_manifest(build)}))
    return path


# --- digesting ---------------------------------------------------------------


@pytest.mark.unit
def test_digest_is_stable_and_indexes_only_immutable_assets(tmp_path: Path) -> None:
    build = _build(tmp_path)
    first = build_manifest(build)
    assert first == build_manifest(build)
    assert first["file_count"] == 6
    # index.html and favicon.svg are release-scoped, served from the release.
    # The .gz/.br siblings live under _app/immutable/ and are therefore ordinary
    # publishable assets with their own digests — nginx serves them directly.
    assert set(first["immutable"]) == {  # type: ignore[arg-type]
        _CHUNK,
        f"{_CHUNK}.gz",
        f"{_CHUNK}.br",
        _ENTRY,
    }


@pytest.mark.unit
def test_changed_content_changes_the_digest(tmp_path: Path) -> None:
    before = build_manifest(_build(tmp_path / "a"))
    after = build_manifest(_build(tmp_path / "b", chunk_body="export const a = 2;"))
    assert before["tree_digest"] != after["tree_digest"]


@pytest.mark.unit
def test_a_dropped_file_changes_the_digest(tmp_path: Path) -> None:
    """The framing binds the file count, so a truncated walk cannot produce a
    digest that is a valid prefix of the complete one."""
    build = _build(tmp_path)
    before = build_manifest(build)
    (build / _ENTRY).unlink()
    assert build_manifest(build)["tree_digest"] != before["tree_digest"]


@pytest.mark.unit
def test_renaming_a_file_changes_the_digest(tmp_path: Path) -> None:
    """Paths are length-prefixed, so moving bytes between names cannot cancel out."""
    build = _build(tmp_path)
    before = build_manifest(build)
    (build / _ENTRY).rename(build / "_app/immutable/entry/other.Def456.js")
    assert build_manifest(build)["tree_digest"] != before["tree_digest"]


@pytest.mark.unit
def test_symlinks_are_rejected_not_skipped(tmp_path: Path) -> None:
    """Skipping would leave the digest blind to them; following would let bytes
    from outside the build tree count as covered."""
    build = _build(tmp_path)
    (tmp_path / "outside.js").write_text("secrets")
    (build / "_app/immutable/chunks/link.js").symlink_to(tmp_path / "outside.js")
    with pytest.raises(AssetError, match="symlink in build tree"):
        build_manifest(build)


@pytest.mark.unit
def test_a_build_without_index_html_is_refused(tmp_path: Path) -> None:
    build = _build(tmp_path)
    (build / "index.html").unlink()
    with pytest.raises(AssetError, match="no index.html"):
        build_manifest(build)


@pytest.mark.unit
def test_verify_reports_a_tampered_build(tmp_path: Path) -> None:
    build = _build(tmp_path)
    manifest = _manifest_file(tmp_path, build)
    (build / _CHUNK).write_text("export const a = 999;")
    with pytest.raises(AssetError, match="tree digest mismatch"):
        verify_build(build, manifest)


@pytest.mark.unit
def test_a_foreign_algorithm_is_refused_rather_than_compared(tmp_path: Path) -> None:
    build = _build(tmp_path)
    manifest = tmp_path / "m.json"
    fragment = build_manifest(build)
    fragment["algorithm"] = "ghsci-frontend-tree-v0"
    manifest.write_text(json.dumps({"frontend": fragment}))
    with pytest.raises(AssetError, match="speaks"):
        verify_build(build, manifest)
    assert ALGORITHM == "ghsci-frontend-tree-v1"


# --- publication -------------------------------------------------------------


@pytest.mark.unit
def test_publish_copies_assets_and_their_compressed_variants(tmp_path: Path) -> None:
    build = _build(tmp_path)
    manifest = _manifest_file(tmp_path, build)
    store = tmp_path / "store"
    counts = publish(build, store, manifest)
    assert counts["published"] == 4  # chunk, its .gz, its .br, and the entry
    assert (store / _CHUNK).read_text() == "export const a = 1;"
    assert (store / f"{_CHUNK}.gz").exists()
    assert (store / f"{_CHUNK}.br").exists()
    # index.html is NOT published — it is release-scoped.
    assert not (store / "index.html").exists()
    assert verify_store(store, manifest) == 4


@pytest.mark.unit
def test_publish_is_idempotent(tmp_path: Path) -> None:
    build = _build(tmp_path)
    manifest = _manifest_file(tmp_path, build)
    store = tmp_path / "store"
    publish(build, store, manifest)
    again = publish(build, store, manifest)
    assert again["published"] == 0
    assert again["present"] == 4


@pytest.mark.unit
def test_published_assets_are_readable_by_the_web_server(tmp_path: Path) -> None:
    """nginx reads the store as its own user. A release's 0640 hardening is
    right for code and wrong for public assets."""
    build = _build(tmp_path)
    store = tmp_path / "store"
    publish(build, store, _manifest_file(tmp_path, build))
    assert (store / _CHUNK).stat().st_mode & 0o777 == 0o644


@pytest.mark.unit
def test_a_name_collision_with_different_bytes_is_fatal(tmp_path: Path) -> None:
    """The whole reason this module exists. `cp -n` would silently accept the
    existing file and nginx would serve the wrong bytes for a year under an
    immutable cache header."""
    build = _build(tmp_path)
    manifest = _manifest_file(tmp_path, build)
    store = tmp_path / "store"
    (store / _CHUNK).parent.mkdir(parents=True)
    (store / _CHUNK).write_text("export const a = 'impostor';")
    with pytest.raises(AssetError, match="different bytes"):
        publish(build, store, manifest)


@pytest.mark.unit
def test_publish_refuses_a_build_that_does_not_match_its_manifest(
    tmp_path: Path,
) -> None:
    build = _build(tmp_path)
    manifest = _manifest_file(tmp_path, build)
    (build / _CHUNK).write_text("export const a = 3;")
    with pytest.raises(AssetError, match="tree digest mismatch"):
        publish(build, store := tmp_path / "store", manifest)
    assert not store.exists() or not any(store.rglob("*.js"))


@pytest.mark.unit
def test_publish_will_not_write_through_a_symlinked_directory(tmp_path: Path) -> None:
    build = _build(tmp_path)
    manifest = _manifest_file(tmp_path, build)
    store = tmp_path / "store"
    (store / "_app/immutable").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (store / "_app/immutable/chunks").symlink_to(elsewhere)
    with pytest.raises(AssetError, match="symlink in store path"):
        publish(build, store, manifest)
    assert not any(elsewhere.iterdir())


@pytest.mark.unit
def test_no_partial_file_survives_a_failed_publish(tmp_path: Path) -> None:
    """A short write must not leave a truncated asset behind — it would be
    served under a one-year immutable header."""
    build = _build(tmp_path)
    manifest = _manifest_file(tmp_path, build)
    store = tmp_path / "store"
    fragment = json.loads(manifest.read_text())
    fragment["frontend"]["immutable"][_CHUNK] = "0" * 64  # a digest nothing matches
    manifest.write_text(json.dumps(fragment))
    with pytest.raises(AssetError, match="tree digest mismatch|hash to"):
        publish(build, store, manifest)
    assert list(store.rglob(".publish-*")) == []


@pytest.mark.unit
def test_verify_store_detects_a_missing_asset(tmp_path: Path) -> None:
    build = _build(tmp_path)
    manifest = _manifest_file(tmp_path, build)
    store = tmp_path / "store"
    publish(build, store, manifest)
    (store / _ENTRY).unlink()
    with pytest.raises(AssetError, match="cannot serve this release"):
        verify_store(store, manifest)


# --- garbage collection ------------------------------------------------------


def _release(releases: Path, name: str, build: Path) -> None:
    target = releases / name
    target.mkdir(parents=True)
    (target / "release-manifest.json").write_text(
        json.dumps({"frontend": build_manifest(build)})
    )


def _age(path: Path, days: int) -> None:
    old = time.time() - days * 86400
    os.utime(path, (old, old))


@pytest.mark.unit
def test_gc_keeps_assets_named_by_any_retained_release(tmp_path: Path) -> None:
    build = _build(tmp_path)
    store = tmp_path / "store"
    publish(build, store, _manifest_file(tmp_path, build))
    releases = tmp_path / "releases"
    _release(releases, "r1", build)
    for asset in store.rglob("*"):
        if asset.is_file():
            _age(asset, 400)
    assert collect(store, releases, keep_days=14, apply=True) == []
    assert (store / _CHUNK).exists()


@pytest.mark.unit
def test_gc_never_sweeps_on_mtime_alone(tmp_path: Path) -> None:
    """The bug this design exists to avoid: an old chunk carried unchanged into
    a new build keeps its original mtime, so an mtime sweep would delete a file
    the current release still references."""
    build = _build(tmp_path)
    store = tmp_path / "store"
    publish(build, store, _manifest_file(tmp_path, build))
    _age(store / _CHUNK, 999)
    releases = tmp_path / "releases"
    _release(releases, "current", build)
    assert collect(store, releases, keep_days=1, apply=True) == []
    assert (store / _CHUNK).exists()


@pytest.mark.unit
def test_gc_deletes_only_unreferenced_assets_past_the_grace_period(
    tmp_path: Path,
) -> None:
    old_build = _build(tmp_path / "old")
    store = tmp_path / "store"
    publish(old_build, store, _manifest_file(tmp_path, old_build, "old.json"))

    new_build = _build(tmp_path / "new", chunk_body="export const a = 2;")
    # Same filename, different bytes would be a collision; give it its own name.
    (new_build / _CHUNK).rename(new_build / "_app/immutable/chunks/app.Zzz999.js")
    (new_build / f"{_CHUNK}.gz").unlink()
    (new_build / f"{_CHUNK}.br").unlink()
    publish(new_build, store, _manifest_file(tmp_path, new_build, "new.json"))

    releases = tmp_path / "releases"
    _release(releases, "r2", new_build)  # only the new release is retained

    for asset in store.rglob("*"):
        if asset.is_file():
            _age(asset, 30)

    # Inside the grace period nothing goes, even though it is unreferenced.
    assert collect(store, releases, keep_days=60, apply=True) == []
    assert (store / _CHUNK).exists()

    swept = collect(store, releases, keep_days=14, apply=True)
    assert _CHUNK in swept
    assert f"{_CHUNK}.gz" in swept
    assert not (store / _CHUNK).exists()
    assert (store / "_app/immutable/chunks/app.Zzz999.js").exists()


@pytest.mark.unit
def test_gc_dry_run_deletes_nothing(tmp_path: Path) -> None:
    build = _build(tmp_path)
    store = tmp_path / "store"
    publish(build, store, _manifest_file(tmp_path, build))
    for asset in store.rglob("*"):
        if asset.is_file():
            _age(asset, 400)
    doomed = collect(store, tmp_path / "empty-releases", keep_days=14, apply=False)
    assert _CHUNK in doomed
    assert (store / _CHUNK).exists()


@pytest.mark.unit
def test_gc_refuses_to_follow_a_symlink_in_the_store(tmp_path: Path) -> None:
    build = _build(tmp_path)
    store = tmp_path / "store"
    publish(build, store, _manifest_file(tmp_path, build))
    victim = tmp_path / "precious.js"
    victim.write_text("not ours to delete")
    (store / "_app/immutable/chunks/sneaky.js").symlink_to(victim)
    with pytest.raises(AssetError, match="symlink in asset store"):
        collect(store, tmp_path / "empty", keep_days=0, apply=True)
    assert victim.exists()


@pytest.mark.unit
def test_gc_tolerates_a_release_with_no_frontend_section(tmp_path: Path) -> None:
    """Releases predating this scheme must not crash collection — and skipping
    them can only retain more, never delete something still referenced."""
    build = _build(tmp_path)
    store = tmp_path / "store"
    publish(build, store, _manifest_file(tmp_path, build))
    releases = tmp_path / "releases"
    (releases / "legacy").mkdir(parents=True)
    (releases / "legacy" / "release-manifest.json").write_text(
        json.dumps({"release_id": "legacy", "wheel": {"sha256": "x"}})
    )
    _release(releases, "current", build)
    assert collect(store, releases, keep_days=14, apply=True) == []
