"""Who the current work is being done on behalf of.

P0 seam 5 of the two-edition programme (ADR 0007; ``docs/architecture/v2/README.md``
§11.F). The FastAPI half of "who is calling" already exists — ``Identity`` and the
session dependencies in ``api/auth_dependencies.py``, and ``request.state.identity``
for anything holding a ``Request``. This is the other half: the carrier a STORAGE
ADAPTER can read, which has no request to hold.

It exists because ``app.state.backend`` is a process singleton. A hosted edition
scopes reads and writes to a tenant by issuing ``set_config`` at the start of a
transaction, and the code that opens that transaction sits underneath the
repository ports, several frames below anything that ever saw HTTP. Passing a
principal down 300 port methods to reach it would change every signature for the
benefit of one edition; a per-request binding does not.

Lives at the package root, imported by both sides, so that ``storage`` never
imports ``api`` and ``api`` never reaches into ``storage`` internals to set it.

**Propagation, which is the whole risk.** Under row-level security a principal
that leaks across a boundary is one tenant's write stamped with another tenant's
id, and nothing about it looks wrong afterwards. ``contextvars`` propagate on
*context copy*, so:

- **Per request — isolated.** Starlette runs each request in its own task, which
  copies the context at creation. A value set during one request is invisible to
  every other, which is why :func:`set_request_principal` needs no teardown.
- **Sync endpoints and DB calls on worker threads — inherited, and correctly so.**
  ``run_in_threadpool`` / ``anyio.to_thread.run_sync`` copy the context into the
  worker thread, so a repository call made there sees the caller's principal. A
  value set *inside* that thread does not propagate back out, which is also right.
- **``asyncio.create_task`` — inherits the SPAWNING context.** Fine for work that
  belongs to the request that started it, wrong for anything outliving it: the
  task keeps a principal whose session may since have ended. Long-lived background
  work must bind its own with :func:`acting_as` rather than inherit.
- **A separate OS process — explicit identity.** The trusted launcher resolves
  the current project owner, carries it in ``WorkerJob.principal_id`` and binds
  it for job execution. Dedicated download/indicator thread pools bind the same
  principal in their initializers; no database unit-of-work context is copied
  across threads. Server-wide maintenance uses a separate backend/login, never
  a special user id or an RLS-bypass flag.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

__all__ = ["acting_as", "current_principal", "set_request_principal"]

_CURRENT_PRINCIPAL: ContextVar[str | None] = ContextVar(
    "ghsci_current_principal", default=None
)


def current_principal() -> str | None:
    """The acting user's id, or ``None`` when there is no authenticated caller.

    ``None`` is the normal, correct answer in the single-machine edition, which
    runs with authentication disabled and has exactly one user. A reader must
    therefore treat ``None`` as "no authenticated caller", not as administrative
    authority. A restricted PostgreSQL login fails closed in that case; the
    compatibility owner edition intentionally has no row-level restriction.
    """
    return _CURRENT_PRINCIPAL.get()


def set_request_principal(user_id: str | None) -> None:
    """Bind the principal for the rest of this request's context.

    No teardown, deliberately: each request already runs in its own task with its
    own copy of the context, so this cannot outlive the request or reach a
    sibling. Use :func:`acting_as` instead wherever that isolation is not
    guaranteed by construction — background tasks, workers, tests.
    """
    _CURRENT_PRINCIPAL.set(user_id)


@contextmanager
def acting_as(user_id: str | None) -> Iterator[None]:
    """Bind the principal for the duration of the block, then restore.

    The explicit form, for every caller that is not a request: background work
    that must not inherit whoever happened to spawn it, and tests that would
    otherwise leak a principal into the next one through a shared context.
    """
    token = _CURRENT_PRINCIPAL.set(user_id)
    try:
        yield
    finally:
        _CURRENT_PRINCIPAL.reset(token)
