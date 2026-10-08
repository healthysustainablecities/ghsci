"""Tier 3 — the per-account storage-usage cache contract.

The cache the administration console reads and the background sweep writes.
What is pinned here is what makes it safe to be invisible to the rest of the
system: a whole-table swap, so deleted accounts self-heal and nothing else has
to remember this table exists.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ghsci.storage.interfaces.user_usage import UserStorageUsage
from ghsci.storage.sqlite.backend import SqliteControlPlane

pytestmark = pytest.mark.contract

_T0 = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    instance = SqliteControlPlane(tmp_path / "control.sqlite")
    try:
        yield instance
    finally:
        instance.close()


def _row(user_id: str, total: int = 30) -> UserStorageUsage:
    return UserStorageUsage(
        user_id=user_id,
        total_bytes=total,
        uploads_bytes=10,
        project_data_bytes=15,
        artifacts_bytes=5,
        measured_at=_T0,
    )


def test_an_unmeasured_installation_reads_empty(plane: SqliteControlPlane) -> None:
    """Empty is not zero. Nothing has been measured, and the console renders
    that as "not measured yet" rather than as accounts holding nothing."""

    assert plane.user_usage.list_all() == {}


def test_rows_round_trip_with_their_breakdown(plane: SqliteControlPlane) -> None:
    plane.user_usage.replace_all([_row("u1")])

    stored = plane.user_usage.list_all()["u1"]
    assert stored.total_bytes == 30
    assert stored.uploads_bytes == 10
    assert stored.project_data_bytes == 15
    assert stored.artifacts_bytes == 5
    assert stored.measured_at == _T0


def test_replace_all_drops_rows_the_new_sweep_did_not_produce(
    plane: SqliteControlPlane,
) -> None:
    """The property that keeps this cache invisible: an account deleted between
    sweeps disappears from it without anything calling in to say so, so account
    deletion needs no hook here."""

    plane.user_usage.replace_all([_row("u1"), _row("u2")])
    plane.user_usage.replace_all([_row("u1")])

    assert set(plane.user_usage.list_all()) == {"u1"}


def test_factory_reset_forgets_every_measurement(plane: SqliteControlPlane) -> None:
    """The ONLINE factory reset keeps the control plane as a file and purges its
    tables by hand. Without this table among them the console would report a
    confident footprint for data deleted seconds earlier."""

    plane.user_usage.replace_all([_row("u1"), _row("u2")])
    plane.purge_global_state()

    assert plane.user_usage.list_all() == {}


def test_negative_bytes_are_refused() -> None:
    """A negative footprint means the measurement is broken, and storing it
    would carry that breakage into a number an administrator trusts.

    Asserted on the model, which is the boundary every caller actually crosses;
    the schema's CHECK constraint is the backstop beneath it. (Reaching past the
    repository to exercise that CHECK directly would mean importing `sqlite3`
    here, which ADR 0003 confines to the storage adapter.)
    """

    with pytest.raises(ValidationError):
        UserStorageUsage(
            user_id="u1",
            total_bytes=-1,
            uploads_bytes=0,
            project_data_bytes=0,
            artifacts_bytes=0,
            measured_at=_T0,
        )
