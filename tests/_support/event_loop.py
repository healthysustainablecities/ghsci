"""Which of a route's steps ran on the event loop."""

from __future__ import annotations

import asyncio
from types import ModuleType
from typing import Any

import pytest


def record_loop_use(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, *names: str
) -> dict[str, bool]:
    """Wrap each function ``names`` of ``module``. Filled as they are called: True
    for one that ran at least once in a thread with a running event loop."""
    seen: dict[str, bool] = {}

    def watch(name: str) -> None:
        original = getattr(module, name)

        def called(*args: Any, **kwargs: Any) -> Any:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                on_loop = False
            else:
                on_loop = True
            seen[name] = seen.get(name, False) or on_loop
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, called)

    for name in names:
        watch(name)
    return seen
