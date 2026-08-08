"""Tier 4 — §6.1: cross-user upload isolation, the concrete hole this closes.

Uploads used to land in ONE flat shared directory whose absolute path was
returned to the client, so any user who learned a path could reference
another user's file. The fix is a per-user *root* over the existing sandbox
validator — so these tests assert the validator's behaviour directly, which
is what every read path (region preview, GTFS preflight, the apply worker)
funnels through.

The variants matter as much as the base case: a review specifically called
for symlink, traversal and canonicalization forms, because a resolver that
only string-compares prefixes lets every one of them through.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ghsci.storage.errors import UnresolvableConfigError
from ghsci.uploads import stage_source_file, user_uploads_root

pytestmark = pytest.mark.integration

_OWNER_A = "11111111-1111-4111-8111-111111111111"
_OWNER_B = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def uploads(tmp_path: Path) -> Path:
    root = tmp_path / "uploads"
    (root / "u" / _OWNER_A).mkdir(parents=True)
    (root / "u" / _OWNER_B).mkdir(parents=True)
    return root


def _file(path: Path, name: str, payload: bytes = b"\x00gpkg") -> Path:
    target = path / name
    target.write_bytes(payload)
    return target


def _stage(
    path: str, uploads: Path, owner: str | None, staging: Path
) -> tuple[str, str]:
    return stage_source_file(
        path,
        uploads_dir=user_uploads_root(uploads, owner),
        staging_dir=staging,
        max_size_bytes=None,
        field_label="region.path",
    )


def test_owner_can_stage_their_own_upload(uploads: Path, tmp_path: Path) -> None:
    mine = _file(uploads / "u" / _OWNER_A, "mine.gpkg")
    staged, digest = _stage(str(mine), uploads, _OWNER_A, tmp_path / "staging")
    assert Path(staged).exists() and digest


def test_another_users_path_is_refused(uploads: Path, tmp_path: Path) -> None:
    """The headline case: A uploads a boundary, B pastes the returned path."""

    theirs = _file(uploads / "u" / _OWNER_B, "theirs.gpkg")
    with pytest.raises(UnresolvableConfigError):
        _stage(str(theirs), uploads, _OWNER_A, tmp_path / "staging")


def test_a_legacy_flat_path_is_refused(uploads: Path, tmp_path: Path) -> None:
    """Pre-cutover files sit in the flat root. Under a per-user root they are
    outside the sandbox, so they resolve only through the owner+project
    catalog (§6.1a) — never merely because they are 'under uploads'."""

    legacy = _file(uploads, "legacy.gpkg")
    with pytest.raises(UnresolvableConfigError):
        _stage(str(legacy), uploads, _OWNER_A, tmp_path / "staging")


def test_traversal_out_of_the_owner_root_is_refused(
    uploads: Path, tmp_path: Path
) -> None:
    theirs = _file(uploads / "u" / _OWNER_B, "theirs.gpkg")
    traversal = f"{uploads}/u/{_OWNER_A}/../{_OWNER_B}/{theirs.name}"
    with pytest.raises(UnresolvableConfigError):
        _stage(traversal, uploads, _OWNER_A, tmp_path / "staging")


def test_symlink_pointing_out_of_the_owner_root_is_refused(
    uploads: Path, tmp_path: Path
) -> None:
    """The validator walks component-by-component with O_NOFOLLOW, so a
    symlink planted inside A's own root cannot redirect the read into B's."""

    theirs = _file(uploads / "u" / _OWNER_B, "theirs.gpkg")
    link = uploads / "u" / _OWNER_A / "shortcut.gpkg"
    os.symlink(theirs, link)
    with pytest.raises(UnresolvableConfigError):
        _stage(str(link), uploads, _OWNER_A, tmp_path / "staging")


def test_symlinked_directory_component_is_refused(
    uploads: Path, tmp_path: Path
) -> None:
    _file(uploads / "u" / _OWNER_B, "theirs.gpkg")
    link_dir = uploads / "u" / _OWNER_A / "peek"
    os.symlink(uploads / "u" / _OWNER_B, link_dir)
    with pytest.raises(UnresolvableConfigError):
        _stage(str(link_dir / "theirs.gpkg"), uploads, _OWNER_A, tmp_path / "staging")


def test_non_normalized_spelling_of_ones_own_path_still_works(
    uploads: Path, tmp_path: Path
) -> None:
    """Canonicalization must not be so strict that a legitimate but oddly
    spelled path is refused — that would push users toward disabling the
    sandbox."""

    mine = _file(uploads / "u" / _OWNER_A, "mine.gpkg")
    odd = f"{uploads}/u/{_OWNER_A}/./{mine.name}"
    staged, _ = _stage(odd, uploads, _OWNER_A, tmp_path / "staging")
    assert Path(staged).exists()


def test_disabled_mode_keeps_the_legacy_flat_root(
    uploads: Path, tmp_path: Path
) -> None:
    """owner_id None ⇒ the pre-auth behaviour, unchanged: this is what makes
    the whole change a no-op until the cutover runs."""

    legacy = _file(uploads, "legacy.gpkg")
    staged, _ = _stage(str(legacy), uploads, None, tmp_path / "staging")
    assert Path(staged).exists()


def test_user_uploads_root_shape() -> None:
    assert user_uploads_root("/data/uploads", None) == Path("/data/uploads")
    assert user_uploads_root("/data/uploads", _OWNER_A) == Path(
        f"/data/uploads/u/{_OWNER_A}"
    )
