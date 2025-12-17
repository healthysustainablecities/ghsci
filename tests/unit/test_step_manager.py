import asyncio

import pytest

from ghsci.api.services.step_manager import with_heartbeat


class DummyStepper:
    def __init__(self):
        self.logs: list[str] = []

    def log(self, message: str, level: str = "info", context=None) -> None:
        self.logs.append(f"{level}:{message}")


def _active_heartbeat_tasks(name: str) -> list[asyncio.Task]:
    target = f"{name}-heartbeat"
    tasks = []
    for t in asyncio.all_tasks():
        try:
            if t.get_name() == target and not t.done():
                tasks.append(t)
        except Exception:
            continue
    return tasks


@pytest.mark.asyncio
async def test_with_heartbeat_accepts_coroutine_object_and_cancels_task():
    stepper = DummyStepper()

    async def op():
        await asyncio.sleep(0.01)
        return 123

    name = "op-coro"
    assert not _active_heartbeat_tasks(name)

    result = await with_heartbeat(name, op(), stepper, interval=0.01)
    assert result == 123

    # Let cancellations settle
    await asyncio.sleep(0)
    assert not _active_heartbeat_tasks(name)


@pytest.mark.asyncio
async def test_with_heartbeat_accepts_callable_returning_coroutine_and_cancels_task():
    stepper = DummyStepper()

    async def op():
        await asyncio.sleep(0.01)
        return "ok"

    name = "op-func"
    assert not _active_heartbeat_tasks(name)

    # Pass async function itself (callable returning coroutine)
    result = await with_heartbeat(name, op, stepper, interval=0.01)
    assert result == "ok"

    await asyncio.sleep(0)
    assert not _active_heartbeat_tasks(name)
