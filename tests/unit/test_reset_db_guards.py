"""Tier 2 — ``reset-db.sh`` must refuse to wipe anything that is not our data dir.

The blast radius changed when storage moved onto the shared vdb volume. That
script deletes ``$DATA_DIR/{projects,cache,uploads,scratch}``, and ``/mnt/work``
itself really holds a ``projects/`` and a ``scratch/`` belonging to other users.
A ``DATA_DIR`` of ``/mnt/work`` — one malformed ``.env`` away — would therefore
destroy unrelated research data.

Three independent guards stand in the way: an explicit unsafe-path list, a
refusal to treat a mount point as a data directory, and an ownership check. These
assertions are static because exercising the real script would stop the service
and destroy its data. Verified by hand against the production paths:
``/mnt/work/ghsci/data`` allows, ``/mnt/work`` blocks.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_RESET_SH = Path(__file__).resolve().parents[2] / "deploy" / "reset-db.sh"


@pytest.fixture(scope="module")
def body() -> str:
    return _RESET_SH.read_text()


@pytest.mark.parametrize("unsafe", ["/mnt", "/mnt/work", "/opt/ghsci", "/"])
def test_unsafe_paths_are_rejected_outright(body: str, unsafe: str) -> None:
    guard = body.partition('case "$DATA_DIR" in')[2].partition("esac")[0]
    assert f"{unsafe} " in guard or f"{unsafe})" in guard or f"{unsafe} |" in guard, (
        f"{unsafe!r} missing from the unsafe-DATA_DIR list"
    )


def test_a_mount_point_is_never_treated_as_a_data_dir(body: str) -> None:
    assert "MOUNT_POINT=" in body
    assert 'findmnt -no TARGET -T "$DATA_DIR"' in body


def test_the_mount_check_fails_closed_when_the_path_cannot_be_read(body: str) -> None:
    """An unreadable path makes findmnt print nothing. Comparing "" against the
    data dir is false, which would wave the delete through on exactly the paths
    too locked-down to inspect — so emptiness must be its own refusal."""
    assert '[ -n "$MOUNT_POINT" ] ||' in body, (
        "empty findmnt output must abort, not fall through to the comparison"
    )


def test_the_data_dir_must_be_owned_by_the_service_account(body: str) -> None:
    assert 'stat -c %U "$DATA_DIR"' in body
    assert '[ "$OWNER" = "ghsci" ]' in body


def test_reset_serializes_with_deployments(body: str) -> None:
    lock = body.index('exec 9>"$APP_DIR/.deploy.lock"')
    assert "flock -n 9 ||" in body[lock:]
    assert lock < body.index("systemctl stop ghsci-api")


def test_only_root_may_run_the_reset(body: str) -> None:
    assert '[ "$(id -u)" -eq 0 ] || {' in body
    assert "sudo -n" not in body


def test_failure_after_stop_makes_a_best_effort_restart(body: str) -> None:
    assert "trap restart_after_failure EXIT" in body
    assert 'if [ "$API_STOPPED" -eq 1 ]; then' in body
    assert "systemctl start ghsci-api || true" in body
    assert "trap - EXIT" in body


def test_the_server_edition_is_refused_before_anything_stops(body: str) -> None:
    """The script deletes files only. On PostgreSQL that would delete the
    control plane and leave every project's rows in the database."""
    guard = body.index("STORAGE__BACKEND=postgres|STORAGE__DSN=.)")
    assert guard < body.index("systemctl stop ghsci-api")
    assert "POST /api/v1/system/reset" in body[guard:]
