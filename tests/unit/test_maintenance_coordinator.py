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
