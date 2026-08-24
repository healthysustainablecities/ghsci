"""The server edition overlay (ADR 0007 P0 seam 7; ADR 0008).

Loaded by ``ghsci.api.build_app`` when ``GHSCI_EDITION=server``, by convention:
edition ``x`` lives in package ``ghsci_x`` and exposes ``register_edition()``. The
core package therefore names nothing here — the only coupling is a string.

This registers nothing yet. It exists so the hook is exercised end to end by a
real installed package rather than only by a stub, and so the place each adapter
goes is already decided when there is something to put in it:

- a Postgres/PostGIS storage backend, via
  ``ghsci.storage.manager.register_backend`` (selected by ``storage.backend``);
- a run launcher, via ``ghsci.api.run_launcher.register_run_launcher``
  (selected by ``queue.backend``).

Setting ``GHSCI_EDITION=server`` today therefore starts an application identical
to the community one. That is deliberate and is the property to preserve: the
overlay must never change behaviour it has not explicitly registered, or the two
editions drift by omission rather than by decision (ADR 0007, invariant 1).
"""

from __future__ import annotations

__all__ = ["register_edition"]


def register_edition() -> None:
    """Register this edition's adapters. Called once, before the app is built.

    Registration must precede selection: ``build_app`` resolves
    ``storage.backend`` and ``queue.backend`` after calling this, and an adapter
    that has not registered by then does not exist yet.

    Deliberately empty rather than absent. An overlay without this function is a
    startup failure by design, so a no-op here is what distinguishes "this edition
    has nothing extra yet" from "this edition is broken".
    """
    return None
