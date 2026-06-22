"""Codename-uniquification shared by every ``ProjectConfigRepository``.

``projects.codename`` is a UNIQUE identity column, but the permissive
draft autosave must never fail on a collision (several blank projects
share a default like ``untitled-project``). The uniquification rule lives here
as one backend-neutral source of truth each ``ProjectConfigRepository`` calls,
rather than re-implemented per adapter (where copies once drifted silently).
"""

from __future__ import annotations

from collections.abc import Callable


def free_codename(codename: str, *, is_taken: Callable[[str], bool]) -> str:
    """First codename not taken by another project: ``codename`` itself,
    else ``{codename}_2``, ``{codename}_3``, ….

    ``is_taken`` answers "does a DIFFERENT project already hold this
    codename?" — each adapter supplies its own predicate. The user's
    intended codename still rides in ``draft_config_json`` and is
    resolved authoritatively at apply.
    """
    candidate = codename
    suffix = 2
    while is_taken(candidate):
        candidate = f"{codename}_{suffix}"
        suffix += 1
    return candidate


__all__ = ["free_codename"]
