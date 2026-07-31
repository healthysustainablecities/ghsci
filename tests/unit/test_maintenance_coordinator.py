"""Shared/exclusive maintenance coordinator (``api.maintenance_coordinator``).

Proves the coordination the factory reset relies on: shared leases run concurrently,
the exclusive lease waits for in-flight shared leases to drain, and while it is
pending/held new shared acquisitions fail fast with ``MaintenanceInProgressError``
rather than blocking.
"""

from __future__ import annotations

import asyncio

import pytest

from ghsci.api.errors import MaintenanceInProgressError
from ghsci.api.maintenance_coordinator import MaintenanceCoordinator

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_shared_leases_are_concurrent() -> None:
    coord = MaintenanceCoordinator()
    both_inside = asyncio.Event()
    count = 0

    async def holder() -> None:
        nonlocal count
        async with coord.shared():
            count += 1
            if count == 2:
                both_inside.set()
            await asyncio.wait_for(both_inside.wait(), timeout=1.0)

    await asyncio.gather(holder(), holder())  # both inside at once → no deadlock
    assert both_inside.is_set()


async def test_exclusive_waits_for_shared_to_drain_then_blocks_new_shared() -> None:
    coord = MaintenanceCoordinator()
    release_shared = asyncio.Event()
    shared_entered = asyncio.Event()

    async def shared_holder() -> None:
        async with coord.shared():
            shared_entered.set()
            await release_shared.wait()

    sh = asyncio.create_task(shared_holder())
    await shared_entered.wait()

    exclusive_ran = asyncio.Event()

    async def resetter() -> None:
        async with coord.exclusive():
            exclusive_ran.set()

    ex = asyncio.create_task(resetter())
    await asyncio.sleep(0.02)  # let exclusive mark itself pending + start waiting

    # Exclusive is pending (waiting for the shared holder to drain): new shared → 503.
    with pytest.raises(MaintenanceInProgressError):
        async with coord.shared():
            pass
    assert not exclusive_ran.is_set()  # still blocked by the in-flight shared lease

    release_shared.set()  # shared drains → exclusive proceeds
    await sh
    await asyncio.wait_for(ex, timeout=1.0)
    assert exclusive_ran.is_set()

    # After the exclusive block exits, shared works again.
    async with coord.shared():
        pass


async def test_second_exclusive_is_refused() -> None:
    coord = MaintenanceCoordinator()
    async with coord.exclusive():
        with pytest.raises(MaintenanceInProgressError):
            async with coord.exclusive():
                pass


# --- deploy admission barrier -------------------------------------------------
#
# The same rejection path, driven by a marker file the deploy script creates. A
# deploy that swapped the release out from under a running apply would leave a
# half-written project database, so the switch waits for real quiescence — and
# "we stopped sending traffic" is not evidence of it. The API refusing the lease
# itself is.


async def test_marker_blocks_new_leases_while_existing_ones_stay_counted() -> None:
    """Existing leases MUST keep their slot: they are what the drain waits for.
    A barrier that also cancelled them would report zero instantly and switch the
    release out from under work still in flight."""
    blocked = False
    coord = MaintenanceCoordinator(admission_blocked=lambda: blocked)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def holder() -> None:
        async with coord.shared():
            entered.set()
            await release.wait()

    task = asyncio.create_task(holder())
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    assert coord.shared_lease_count == 1

    blocked = True
    with pytest.raises(MaintenanceInProgressError):
        async with coord.shared():
            pass
    # The in-flight lease is untouched — the drain has something to wait for.
    assert coord.shared_lease_count == 1
    assert coord.admission_blocked is True
    assert coord.idle is False

    release.set()
    await task
    assert coord.shared_lease_count == 0
    assert coord.idle is True


async def test_marker_is_re_read_per_acquisition() -> None:
    """The deploy creates the marker while this process is already running, and
    removes it again on every exit path. A value cached at startup would make the
    barrier both useless and unremovable."""
    blocked = True
    coord = MaintenanceCoordinator(admission_blocked=lambda: blocked)

    with pytest.raises(MaintenanceInProgressError):
        async with coord.shared():
            pass

    blocked = False
    async with coord.shared():
        assert coord.shared_lease_count == 1


async def test_idle_event_is_not_replaced_while_a_lease_is_held() -> None:
    """Deadlock regression, asserted on the event's identity.

    ``exclusive()`` captures ``self._idle`` and awaits *that object*. Replacing
    it while ``_shared > 0`` would leave the waiter holding an event nobody ever
    sets — a factory reset that hangs forever with no error to point at.

    Identity, not behaviour, because behaviour cannot see it: a pending exclusive
    already refuses every new shared lease, so no black-box sequence can reach
    the replacement. The guard is defensive against a future change that lets a
    lease start during a drain — which is precisely the shape of the admission
    barrier added below — so it is pinned directly. Mutation-checked: drop the
    ``_shared == 0`` condition and this fails.
    """
    coord = MaintenanceCoordinator()
    release = asyncio.Event()
    captured: list[object] = []

    async def holder(mark: asyncio.Event) -> None:
        async with coord.shared():
            captured.append(coord._idle)  # noqa: SLF001 — the invariant IS the identity
            mark.set()
            await release.wait()

    first_in, second_in = asyncio.Event(), asyncio.Event()
    first = asyncio.create_task(holder(first_in))
    await asyncio.wait_for(first_in.wait(), timeout=1.0)
    second = asyncio.create_task(holder(second_in))
    await asyncio.wait_for(second_in.wait(), timeout=1.0)

    assert coord.shared_lease_count == 2
    assert captured[0] is captured[1], "the second lease replaced the idle event"

    release.set()
    await asyncio.gather(first, second)


async def test_exclusive_still_wakes_when_admission_blocks_mid_drain() -> None:
    """The barrier and the factory reset have to coexist.

    A deploy can raise the marker while a reset is already draining. The reset's
    waiter must still wake when the last lease exits — otherwise raising the
    marker would wedge an unrelated operation that was nearly finished.
    """
    blocked = False
    coord = MaintenanceCoordinator(admission_blocked=lambda: blocked)
    entered = asyncio.Event()
    release = asyncio.Event()
    exclusive_ran = asyncio.Event()

    async def holder() -> None:
        async with coord.shared():
            entered.set()
            await release.wait()

    async def resetter() -> None:
        async with coord.exclusive():
            exclusive_ran.set()

    holder_task = asyncio.create_task(holder())
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    reset_task = asyncio.create_task(resetter())
    await asyncio.sleep(0)  # let exclusive() capture _idle and start waiting

    blocked = True  # the deploy marker appears mid-drain
    with pytest.raises(MaintenanceInProgressError):
        async with coord.shared():
            pass

    release.set()
    await holder_task
    # The waiter must still wake. Without the preserved `_shared == 0` guard this
    # times out instead.
    await asyncio.wait_for(exclusive_ran.wait(), timeout=1.0)
    await reset_task
