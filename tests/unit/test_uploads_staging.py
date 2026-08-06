"""Tier 2 — ``ghsci.uploads`` staging sandbox.

``stage_source_file`` copies a client-supplied upload into the API trust
boundary via a symlink-safe, ``dir_fd``-relative ``openat`` walk. Codex
adversarial review (region #2) flagged that the *root* open lacked
``O_NOFOLLOW`` while every child component had it — a post-resolve swap of the
uploads root to a symlink could escape the sandbox. This pins the root open to
``O_NOFOLLOW`` so the whole walk is symlink-safe.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

import ghsci.uploads as uploads
from ghsci.storage.errors import UnresolvableConfigError


def _make_uploads(tmp_path: Path) -> tuple[Path, Path, Path]:
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    src = uploads_dir / "region.gpkg"
    src.write_bytes(b"dummy region bytes")
    staging_dir = tmp_path / "staging"
    return uploads_dir, src, staging_dir


def test_stage_source_file_opens_uploads_root_with_nofollow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if not hasattr(os, "O_NOFOLLOW"):  # pragma: no cover - platform without it
        pytest.skip("O_NOFOLLOW unavailable on this platform")

    uploads_dir, src, staging_dir = _make_uploads(tmp_path)

    real_open = os.open
    calls: list[tuple[str, int]] = []

    def spy_open(path, flags, *args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            recorded = os.fspath(path)
        except TypeError:  # an int fd, not a path
            recorded = str(path)
        calls.append((str(recorded), flags))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy_open)

    uploads.stage_source_file(
        str(src),
        uploads_dir=str(uploads_dir),
        staging_dir=str(staging_dir),
        max_size_bytes=None,
    )

    # The root open is the os.open whose path resolves to the uploads dir itself
    # (children are opened by relative name via dir_fd). It must carry O_NOFOLLOW.
    root_real = os.path.realpath(str(uploads_dir))
    root_open_flags = [
        flags
        for path, flags in calls
        if os.path.isabs(path) and os.path.realpath(path) == root_real
    ]
    assert root_open_flags, "uploads root was never opened"
    assert root_open_flags[0] & os.O_NOFOLLOW, "uploads root open must use O_NOFOLLOW"
    assert root_open_flags[0] & os.O_DIRECTORY, "uploads root open must use O_DIRECTORY"


def test_stage_source_file_copies_bytes_and_hashes(tmp_path: Path) -> None:
    uploads_dir, src, staging_dir = _make_uploads(tmp_path)

    staged_path, digest = uploads.stage_source_file(
        str(src),
        uploads_dir=str(uploads_dir),
        staging_dir=str(staging_dir),
        max_size_bytes=None,
    )

    staged = Path(staged_path)
    assert staged.parent == staging_dir
    assert staged.read_bytes() == src.read_bytes()
    assert digest == hashlib.sha256(src.read_bytes()).hexdigest()


# ---------------------------------------------------------------------
# extra_allowed_paths — the exact-file bundled-data allowlist.
# ---------------------------------------------------------------------


def _make_bundled(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """An uploads sandbox plus a 'bundled' file OUTSIDE it."""
    uploads_dir, src, staging_dir = _make_uploads(tmp_path)
    bundled_dir = tmp_path / "pkgdata"
    bundled_dir.mkdir()
    bundled = bundled_dir / "example.geojson"
    bundled.write_bytes(b'{"type":"FeatureCollection","features":[]}')
    return uploads_dir, staging_dir, bundled_dir, bundled


def test_stage_source_file_allowlisted_exact_file_stages(tmp_path: Path) -> None:
    """A file outside uploads_dir stages iff its exact resolved path is
    allowlisted — same copy+hash pipeline as an uploaded file."""
    uploads_dir, staging_dir, _bundled_dir, bundled = _make_bundled(tmp_path)

    staged_path, digest = uploads.stage_source_file(
        str(bundled),
        uploads_dir=str(uploads_dir),
        staging_dir=str(staging_dir),
        max_size_bytes=None,
        extra_allowed_paths=frozenset({bundled}),
    )

    staged = Path(staged_path)
    assert staged.parent == staging_dir
    assert staged.read_bytes() == bundled.read_bytes()
    assert digest == hashlib.sha256(bundled.read_bytes()).hexdigest()


def test_stage_source_file_sibling_of_allowlisted_file_rejected(
    tmp_path: Path,
) -> None:
    """Exact-path semantics: a DIFFERENT file in the same directory as an
    allowlisted one stays untrusted (a directory-root trust was deliberately
    rejected — Codex finding)."""
    uploads_dir, staging_dir, bundled_dir, bundled = _make_bundled(tmp_path)
    sibling = bundled_dir / "other.geojson"
    sibling.write_bytes(b"{}")

    with pytest.raises(UnresolvableConfigError, match="outside"):
        uploads.stage_source_file(
            str(sibling),
            uploads_dir=str(uploads_dir),
            staging_dir=str(staging_dir),
            max_size_bytes=None,
            extra_allowed_paths=frozenset({bundled}),
        )


def test_stage_source_file_outside_everything_still_rejected(
    tmp_path: Path,
) -> None:
    uploads_dir, staging_dir, _bundled_dir, bundled = _make_bundled(tmp_path)
    stray = tmp_path / "stray.geojson"
    stray.write_bytes(b"{}")

    with pytest.raises(UnresolvableConfigError, match="outside"):
        uploads.stage_source_file(
            str(stray),
            uploads_dir=str(uploads_dir),
            staging_dir=str(staging_dir),
            max_size_bytes=None,
            extra_allowed_paths=frozenset({bundled}),
        )


def test_stage_source_file_symlink_at_allowlisted_path_rejected(
    tmp_path: Path,
) -> None:
    """A symlink PLACED AT the allowlisted path (e.g. the bundled file swapped
    for a link post-install) passes the path-equality check but must still be
    refused by the O_NOFOLLOW leaf open."""
    uploads_dir, staging_dir, _bundled_dir, bundled = _make_bundled(tmp_path)
    target = tmp_path / "target.geojson"
    target.write_bytes(b"{}")
    bundled.unlink()
    bundled.symlink_to(target)

    with pytest.raises(UnresolvableConfigError, match="symlink"):
        uploads.stage_source_file(
            str(bundled),
            uploads_dir=str(uploads_dir),
            staging_dir=str(staging_dir),
            max_size_bytes=None,
            extra_allowed_paths=frozenset({bundled}),
        )


def test_stage_source_file_symlink_elsewhere_to_allowlisted_rejected(
    tmp_path: Path,
) -> None:
    """A symlink at an UNTRUSTED location pointing at an allowlisted file
    resolves to the symlink's own (parent-resolved) path — not in the
    allowlist → rejected."""
    uploads_dir, staging_dir, _bundled_dir, bundled = _make_bundled(tmp_path)
    elsewhere = tmp_path / "alias.geojson"
    elsewhere.symlink_to(bundled)

    with pytest.raises(UnresolvableConfigError, match="outside"):
        uploads.stage_source_file(
            str(elsewhere),
            uploads_dir=str(uploads_dir),
            staging_dir=str(staging_dir),
            max_size_bytes=None,
            extra_allowed_paths=frozenset({bundled}),
        )


def test_bundled_example_assets_ship_and_resolve() -> None:
    """Packaging smoke: all example assets resolve via importlib.resources
    (guards renames; a wheel-build check would be the full guarantee)."""
    from ghsci.bundled_data import (
        LAS_PALMAS_GTFS_ZIP,
        LAS_PALMAS_OSM_PBF,
        LAS_PALMAS_POP_TIF,
        LAS_PALMAS_REGION_GEOJSON,
        bundled_data_path,
    )

    for name in (
        LAS_PALMAS_REGION_GEOJSON,
        LAS_PALMAS_OSM_PBF,
        LAS_PALMAS_POP_TIF,
        LAS_PALMAS_GTFS_ZIP,
    ):
        path = bundled_data_path(name)
        assert path.is_file()
        assert path.stat().st_size > 0
