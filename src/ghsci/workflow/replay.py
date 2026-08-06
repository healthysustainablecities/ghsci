"""SSE replay planning.

What a workflow event stream owes a client on connect, decided as pure data so
the transport does not have to reason about it (ADR 0003 D17).

Two connections that look alike and are not:

* **Initial** — no ``Last-Event-ID``. The client has no state, so it needs a
  snapshot and everything after it. Replaying the historical log here would
  make opening a page re-deliver every event a long workflow ever produced, to
  a client that only wanted to know what is true now.
* **Reconnect** — the client has seen up to ``C`` and needs exactly ``C+1`` and
  onward. A snapshot alone would be enough to be *correct* but would discard
  the ordering the client has already rendered.

The high-water mark is the highest **committed** sequence, never
``next_event_sequence - 1``. The allocator burns numbers that rolled-back
transactions never commit, so it runs ahead of what a reader can retrieve, and
a snapshot labelled with the allocator's value would tell a client to wait for
an event that will never arrive.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ReplayPlan:
    """What to send, in order, before switching to live delivery."""

    reset: bool
    """The client's cursor predates retention.

    It cannot be caught up incrementally, so it is told to discard what it has
    and start from the snapshot. Silently skipping the gap instead would leave
    it rendering a timeline with a hole it cannot see.
    """

    replay_from: int | None
    """First sequence to replay, or ``None`` when there is nothing to replay."""

    snapshot_at: int
    """The sequence the snapshot is labelled with — the client's new cursor."""

    @property
    def replays_history(self) -> bool:
        return self.replay_from is not None


def plan_replay(
    *,
    last_event_id: int | None,
    high_water_mark: int,
    oldest_retained: int = 1,
) -> ReplayPlan:
    """Decide what a connecting client needs.

    ``oldest_retained`` is the lowest sequence still stored; anything at or
    above it can be replayed. It defaults to 1 because retention is not enabled
    yet — the policy is defined before anything deletes, so this argument
    exists and is honoured from the start rather than being retrofitted once
    events start disappearing.
    """

    if high_water_mark < 0:
        raise ValueError("high_water_mark cannot be negative")

    if last_event_id is None:
        # Initial connection: state now, then whatever follows. No history.
        return ReplayPlan(reset=False, replay_from=None, snapshot_at=high_water_mark)

    if last_event_id >= high_water_mark:
        # Already current, or ahead of us — which happens when a reconnect races
        # a write that has not committed. Treated as current rather than as an
        # error: the client will receive the missing events live.
        return ReplayPlan(reset=False, replay_from=None, snapshot_at=high_water_mark)

    if last_event_id + 1 < oldest_retained:
        # The gap between what the client has and what is still stored cannot be
        # filled. Say so, rather than skipping it.
        return ReplayPlan(reset=True, replay_from=None, snapshot_at=high_water_mark)

    return ReplayPlan(
        reset=False, replay_from=last_event_id + 1, snapshot_at=high_water_mark
    )


def parse_last_event_id(raw: str | None) -> int | None:
    """Read the ``Last-Event-ID`` header, tolerating rubbish.

    The header is client-supplied and echoed back from whatever the client
    stored, so a malformed one is treated as absent — a fresh snapshot is
    always safe, while rejecting the connection would strand a client that can
    otherwise recover on its own.
    """

    if raw is None:
        return None
    try:
        value = int(raw.strip())
    except (ValueError, AttributeError):
        return None
    return value if value >= 0 else None


__all__ = ["ReplayPlan", "parse_last_event_id", "plan_replay"]
