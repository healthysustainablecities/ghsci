"""The principal carrier (ADR 0007 P0 seam 5).

The semantics under test are propagation, because that is where the damage is.
Under row-level security a principal that crosses a boundary it should not is one
tenant's write stamped with another tenant's id — and nothing about the result
looks wrong afterwards. These pin each boundary the module documents, so a change
in Python's or anyio's context handling surfaces here rather than in a data leak.
"""

from __future__ import annotations

import asyncio
from typing import Any

import anyio.to_thread
import pytest

from ghsci.principal import acting_as, current_principal, set_request_principal

pytestmark = pytest.mark.unit


def test_no_caller_means_no_principal() -> None:
    """The single-machine edition runs with auth disabled and never binds one."""
    assert current_principal() is None


def test_acting_as_restores_the_previous_value() -> None:
    with acting_as("alice"):
        assert current_principal() == "alice"
        with acting_as("bob"):
            assert current_principal() == "bob"
        assert current_principal() == "alice"
    assert current_principal() is None


@pytest.mark.asyncio
async def test_concurrent_tasks_cannot_see_each_other_s_principal() -> None:
    """THE isolation guarantee `set_request_principal` relies on to need no
    teardown: Starlette runs each request in its own task, and a task copies the
    context at creation. If this ever stopped holding, one request could be
    scoped by another's user."""
    seen: dict[str, str | None] = {}
    started = asyncio.Event()

    async def request(name: str, user: str) -> None:
        set_request_principal(user)
        started.set()
        await asyncio.sleep(0)  # force interleaving
        seen[name] = current_principal()

    await asyncio.gather(request("a", "alice"), request("b", "bob"))

    assert seen == {"a": "alice", "b": "bob"}
    # And neither escaped into the parent that spawned them.
    assert current_principal() is None


@pytest.mark.asyncio
async def test_a_worker_thread_inherits_the_caller_s_principal() -> None:
    """Sync endpoints and blocking DB calls run on anyio's thread pool. A
    repository call made there MUST see the caller — this is the path a storage
    adapter's transaction actually takes."""
    with acting_as("carol"):
        seen = await anyio.to_thread.run_sync(current_principal)
    assert seen == "carol"


@pytest.mark.asyncio
async def test_a_principal_set_inside_a_worker_thread_does_not_escape() -> None:
    """The thread gets a copy, so it cannot rebind the caller's context — which
    is what stops a stray `set` deep in a call stack from re-scoping the request
    that made it."""

    def _rebind() -> None:
        set_request_principal("mallory")

    with acting_as("carol"):
        await anyio.to_thread.run_sync(_rebind)
        assert current_principal() == "carol"


@pytest.mark.asyncio
async def test_a_spawned_task_inherits_the_spawning_principal() -> None:
    """Pinned because it is a sharp edge, not because it is desirable.

    `create_task` copies the context at creation, so background work keeps
    whoever spawned it — correct for work belonging to that request, wrong for
    anything outliving it, whose session may since have ended. Work in that
    second category must bind its own with `acting_as` rather than inherit.
    """
    seen: list[str | None] = []

    async def background() -> None:
        seen.append(current_principal())

    with acting_as("dave"):
        task = asyncio.create_task(background())
    await task

    assert seen == ["dave"]


def test_the_identity_funnel_binds_the_principal() -> None:
    """Every session dependency resolves through `_resolve_identity`; binding
    there rather than in each of them is what stops one route being scoped by
    nobody. Nothing reads the principal yet — the Postgres adapter does not exist
    — so this test is the only thing that would notice the call being removed.
    (An access token's funnel binds it too:
    ``tests/e2e/test_personal_access_tokens.py``.)
    """
    from ghsci.api.auth_dependencies import _resolve_identity

    class _Repo:
        def __enter__(self) -> _Repo:
            return self

        def __exit__(self, *exc: Any) -> None:
            return None

    class _Sessions:
        def resolve(self, *_a: Any, **_k: Any) -> tuple[Any, Any]:
            return (object(), type("U", (), {"id": "user-42"})())

        def touch_if_stale(self, *_a: Any, **_k: Any) -> None:
            return None

    runtime = type(
        "RT",
        (),
        {
            "settings": type("S", (), {"cookie_name": "sid"})(),
            "store": type("St", (), {"repository": lambda self: _Repo()})(),
            "sessions": _Sessions(),
        },
    )()
    request = type(
        "Req",
        (),
        {"cookies": {"sid": "raw"}, "headers": {}, "state": type("S", (), {})()},
    )()

    with acting_as(None):
        identity = _resolve_identity(request, runtime)
        assert identity is not None
        assert current_principal() == "user-42"
