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


# Content that staging accepts, so only the sandbox can refuse a file here.
_GEOJSON = b'{"type":"FeatureCollection","features":[]}'


def _file(path: Path, name: str, payload: bytes = _GEOJSON) -> Path:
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
    """Also under an odd spelling: refusing a legitimate but non-normalised
    path would push users toward disabling the sandbox."""

    mine = _file(uploads / "u" / _OWNER_A, "mine.geojson")
    for spelling in (str(mine), f"{uploads}/u/{_OWNER_A}/./{mine.name}"):
        staged, digest = _stage(spelling, uploads, _OWNER_A, tmp_path / "staging")
        assert Path(staged).exists() and digest


@pytest.mark.parametrize(
    "case",
    ["another_user", "legacy_flat", "traversal", "symlink", "symlinked_directory"],
)
def test_a_path_outside_the_owner_root_is_refused(
    case: str, uploads: Path, tmp_path: Path
) -> None:
    """The headline case: A uploads a boundary, B pastes the returned path.

    Pre-cutover files sit in the flat root: under a per-user root they resolve
    only through the owner+project catalog (§6.1a), never merely because they
    are 'under uploads'. The validator walks component by component with
    O_NOFOLLOW, so a link planted inside A's own root cannot redirect the read
    into B's."""

    theirs = _file(uploads / "u" / _OWNER_B, "theirs.geojson")
    legacy = _file(uploads, "legacy.geojson")
    link = uploads / "u" / _OWNER_A / "shortcut.geojson"
    os.symlink(theirs, link)
    link_dir = uploads / "u" / _OWNER_A / "peek"
    os.symlink(theirs.parent, link_dir)
    path = {
        "another_user": str(theirs),
        "legacy_flat": str(legacy),
        "traversal": f"{uploads}/u/{_OWNER_A}/../{_OWNER_B}/{theirs.name}",
        "symlink": str(link),
        "symlinked_directory": str(link_dir / theirs.name),
    }[case]

    with pytest.raises(UnresolvableConfigError):
        _stage(path, uploads, _OWNER_A, tmp_path / "staging")


def test_disabled_mode_keeps_the_legacy_flat_root(
    uploads: Path, tmp_path: Path
) -> None:
    """owner_id None ⇒ the pre-auth behaviour, unchanged: this is what makes
    the whole change a no-op until the cutover runs."""

    legacy = _file(uploads, "legacy.geojson")
    staged, _ = _stage(str(legacy), uploads, None, tmp_path / "staging")
    assert Path(staged).exists()


def test_user_uploads_root_shape() -> None:
    assert user_uploads_root("/data/uploads", None) == Path("/data/uploads")
    assert user_uploads_root("/data/uploads", _OWNER_A) == Path(
        f"/data/uploads/u/{_OWNER_A}"
    )
