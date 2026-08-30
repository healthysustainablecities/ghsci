"""Edition overlay loading — registration precedes selection, in every process.

Moved out of ``ghsci.api.app`` because the composition root is no longer the
only process that selects a backend by name: the apply worker subprocess builds
its own project-tier handle from the deployment it was handed, and an overlay
that never loaded there means "unknown storage backend" the moment a
non-community edition tries to run a phase. One loader, imported by both.
"""

from __future__ import annotations

import importlib
import re

_EDITION_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def load_edition_overlay(edition: str) -> None:
    """Import and register the overlay this edition needs, if it has one.

    ADR 0007 P0 seam 7. The community edition returns immediately and imports
    nothing — the default install must not probe for packages it will never have.

    An overlay is found by CONVENTION: edition ``x`` lives in module ``ghsci_x``
    and exposes ``register_edition()``, which registers its storage backend and
    run launcher under the names its config then selects. Convention rather than
    an ``entry_points`` scan, for the reason the storage registry gives: discovery
    would load adapters nobody asked for and make "what am I running" a question
    about the installed environment.

    The name is validated and prefixed rather than used as a module path. Importing
    a module named by configuration is code execution chosen by configuration, and
    an unconstrained name would let any installed module be imported by editing an
    environment variable; ``ghsci_`` bounds that to a deliberate namespace.

    Every failure is raised at startup with the name that was tried. An edition
    whose overlay is missing must refuse to boot: continuing would silently fall
    back to community behaviour, which for a hosted edition means serving
    unscoped, unauthenticated data from a single-user code path.
    """
    if edition == "community":
        return
    if not _EDITION_NAME.fullmatch(edition):
        raise ValueError(
            f"invalid edition {edition!r}: expected a lowercase identifier "
            "(letters, digits, underscore), which names the overlay package "
            "`ghsci_<edition>`"
        )
    module_name = f"ghsci_{edition}"
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        raise ValueError(
            f"edition {edition!r} requires the {module_name!r} package, which is "
            "not installed"
        ) from exc
    register = getattr(module, "register_edition", None)
    if not callable(register):
        raise ValueError(
            f"{module_name!r} does not expose a callable `register_edition()`, so "
            f"edition {edition!r} cannot register its adapters"
        )
    register()


__all__ = ["load_edition_overlay"]
