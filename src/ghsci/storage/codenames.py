"""Codename-uniquification shared by every ``ProjectConfigRepository``.

``projects.codename`` is unique **per owner** (21_MULTI_USER.md §6.3), but the
permissive draft autosave must never fail on a collision (several blank
projects share a default like ``untitled-project``). The uniquification rule
lives here as one backend-neutral source of truth each
``ProjectConfigRepository`` calls, rather than re-implemented per adapter (where
copies once drifted silently).

Owner scoping is what makes the suffix rare rather than routine. Before it, two
users instantiating the same example both wanted ``las-palmas`` and the second
was renamed over a project they could not see.
"""

from __future__ import annotations

from collections.abc import Callable


def free_codename(codename: str, *, is_taken: Callable[[str], bool]) -> str:
    """First codename not taken by another project: ``codename`` itself,
    else ``{codename}_2``, ``{codename}_3``, ….

    ``is_taken`` answers "does a DIFFERENT project **of the same owner**
    already hold this codename?" — each adapter supplies its own predicate,
    bound to the owner the row will land under.

    The assigned codename is written into the draft as well as the column. An
    earlier version of this docstring claimed the user's intended codename
    "rides in ``draft_config_json`` and is resolved authoritatively at apply";
    that was false, and the divergence it described made a project permanently
    unrunnable — apply compares the stored row against the config and refuses a
    project whose draft says ``x`` while its row says ``x_2``, on every run,
    naming a codename the user never chose.
    """
    candidate = codename
    suffix = 2
    while is_taken(candidate):
        candidate = f"{codename}_{suffix}"
        suffix += 1
    return candidate


__all__ = ["free_codename"]
