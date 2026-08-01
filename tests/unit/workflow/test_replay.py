"""Tier 2 — SSE replay planning.

The current endpoint has no ``Last-Event-ID`` handling at all — zero hits
repo-wide — and resyncs purely by re-snapshotting. That is correct but
lossy: a reconnecting client discards the ordering it has already rendered.

These pin the distinction between a client with no state and one with a cursor,
and the two edges that make the difference dangerous rather than merely
suboptimal: a gap that cannot be filled, and a cursor ahead of what has
committed.
"""

from __future__ import annotations

import pytest

from ghsci.workflow.replay import parse_last_event_id, plan_replay

pytestmark = pytest.mark.unit


# --- Initial connection -----------------------------------------------


def test_an_initial_connection_gets_a_snapshot_and_no_history() -> None:
    """Opening a page must not re-deliver every event a long workflow produced."""
    plan = plan_replay(last_event_id=None, high_water_mark=500)

    assert plan.snapshot_at == 500
    assert not plan.replays_history
    assert not plan.reset


def test_an_initial_connection_to_a_workflow_with_no_events() -> None:
    plan = plan_replay(last_event_id=None, high_water_mark=0)

    assert plan.snapshot_at == 0
    assert not plan.replays_history


# --- Reconnect --------------------------------------------------------


def test_a_reconnect_replays_exactly_what_was_missed() -> None:
    plan = plan_replay(last_event_id=7, high_water_mark=10)

    assert plan.replay_from == 8, "the event after the last one seen"
    assert plan.snapshot_at == 10
    assert not plan.reset


def test_a_current_client_replays_nothing() -> None:
    plan = plan_replay(last_event_id=10, high_water_mark=10)

    assert not plan.replays_history
    assert plan.snapshot_at == 10


def test_a_cursor_ahead_of_the_high_water_mark_is_not_an_error() -> None:
    """A reconnect can race a write that has not committed.

    Treated as current: the client receives the missing events live. Rejecting
    the connection would strand it over a condition that resolves itself.
    """
    plan = plan_replay(last_event_id=12, high_water_mark=10)

    assert not plan.reset
    assert not plan.replays_history


# --- Retention --------------------------------------------------------


def test_a_cursor_predating_retention_resets_rather_than_skipping() -> None:
    """Silently skipping the gap would leave the client rendering a timeline
    with a hole it cannot see."""
    plan = plan_replay(last_event_id=2, high_water_mark=100, oldest_retained=50)

    assert plan.reset
    assert not plan.replays_history
    assert plan.snapshot_at == 100


def test_a_cursor_exactly_at_the_retention_boundary_still_replays() -> None:
    """The boundary is inclusive: sequence 50 is retained, so a client that saw
    49 can be caught up from 50."""
    plan = plan_replay(last_event_id=49, high_water_mark=100, oldest_retained=50)

    assert not plan.reset
    assert plan.replay_from == 50


def test_retention_defaults_to_keeping_everything() -> None:
    """Retention is defined before anything deletes, so the argument is
    honoured from the start rather than retrofitted."""
    plan = plan_replay(last_event_id=1, high_water_mark=1000)

    assert not plan.reset
    assert plan.replay_from == 2


# --- Header parsing ---------------------------------------------------


def test_a_missing_header_reads_as_an_initial_connection() -> None:
    assert parse_last_event_id(None) is None


def test_a_malformed_header_reads_as_an_initial_connection() -> None:
    """Client-supplied and echoed back from whatever the client stored.

    A fresh snapshot is always safe; rejecting the connection would strand a
    client that can otherwise recover on its own.
    """
    for raw in ("", "  ", "abc", "1.5", "12x"):
        assert parse_last_event_id(raw) is None


def test_a_negative_header_reads_as_an_initial_connection() -> None:
    assert parse_last_event_id("-1") is None


def test_a_valid_header_parses() -> None:
    assert parse_last_event_id(" 42 ") == 42
    assert parse_last_event_id("0") == 0


def test_a_negative_high_water_mark_is_rejected() -> None:
    """Sequences start at 1 and 0 means "nothing committed"; below that is a
    caller bug, not a state to plan around."""
    with pytest.raises(ValueError, match="high_water_mark"):
        plan_replay(last_event_id=None, high_water_mark=-1)
