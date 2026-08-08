"""Tier 2 — §4.0: the six mode×sentinel combinations + the restore shape."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ghsci.auth.activation import (
    SENTINEL_CONTENT,
    ActivationStateError,
    check_startup_invariants,
    check_store_marker,
)
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.interfaces.identity import META_ACTIVATION
from tests._support.identity import auth_store

pytestmark = pytest.mark.unit


def _settings(mode: str, sentinel: Path) -> AuthSettings:
    return AuthSettings(mode=mode, sentinel_path=sentinel)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("mode", "sentinel_exists", "starts"),
    [
        ("disabled", False, True),
        ("bootstrap", False, True),
        ("enforced", False, False),
        ("disabled", True, False),
        ("bootstrap", True, False),
        ("enforced", True, True),
    ],
)
def test_six_mode_sentinel_combinations(
    tmp_path: Path, mode: str, sentinel_exists: bool, starts: bool
) -> None:
    """The symmetric table: pre-auth semantics refuse after cutover, and
    enforcement refuses without it — an env edit can never skip the
    activation validations."""

    sentinel = tmp_path / ".auth-enforced"
    if sentinel_exists:
        sentinel.write_text(SENTINEL_CONTENT)
    settings = _settings(mode, sentinel)
    if starts:
        check_startup_invariants(settings)
    else:
        with pytest.raises(ActivationStateError):
            check_startup_invariants(settings)


def test_restored_preactivation_backup_fails_closed(tmp_path: Path) -> None:
    """Sentinel present + no auth_meta marker = a restored pre-activation
    backup; startup must refuse with the repair instruction, not serve."""

    sentinel = tmp_path / ".auth-enforced"
    sentinel.write_text(SENTINEL_CONTENT)
    settings = _settings("enforced", sentinel)
    with auth_store(tmp_path) as store:
        with store.repository() as repo:
            with pytest.raises(ActivationStateError, match="pre-activation"):
                check_store_marker(settings, repo)
            # After the marker is mirrored (what activate/restore do), fine.
            repo.set_meta(META_ACTIVATION, "1", at=datetime.now(UTC))
            check_store_marker(settings, repo)


def test_store_marker_not_required_outside_enforced(tmp_path: Path) -> None:
    settings = _settings("bootstrap", tmp_path / ".auth-enforced")
    with auth_store(tmp_path) as store:
        with store.repository() as repo:
            check_store_marker(settings, repo)  # no raise
