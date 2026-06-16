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
