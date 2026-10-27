"""The ``type`` URI of every RFC 9457 problem this API answers.

Dependency-free on purpose: the pure-ASGI guards (``origin_guard``,
``network_guard``) encode their refusals at import and must not pull in the
FastAPI error machinery to name them.
"""

from __future__ import annotations

from typing import Final

#: A problem's ``type`` is this base plus its ``code``: a promise that
#: ``docs/errors.md`` has a row for it.
PROBLEM_TYPE_BASE: Final = "https://docs.ghsci.org/errors/"


def problem_type(code: str) -> str:
    """The ``type`` URI of the problem ``code``."""
    return f"{PROBLEM_TYPE_BASE}{code}"


__all__ = ["PROBLEM_TYPE_BASE", "problem_type"]
