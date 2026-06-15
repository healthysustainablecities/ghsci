"""Shared Pydantic param validation for the loader runner + indicator worker.

Both validate a raw params dict against an optional Pydantic model and raise a
subsystem-specific error on failure; they differ only in the error *type* and
whether the caller keeps the typed model (the indicator worker) or dumps it
(the loader runner). The ``ValidationError`` message extraction (and its
empty-errors guard) used to live in two near-identical copies — this is the one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel


def validate_params(
    model: type[BaseModel] | None,
    raw: dict[str, Any],
    *,
    on_error: Callable[[str], Exception],
) -> BaseModel | dict[str, Any]:
    """Validate ``raw`` against ``model`` and return the validated **model
    instance** (or ``dict(raw)`` when ``model`` is ``None``).

    On a ``ValidationError`` raise ``on_error(message)`` where ``message`` is the
    first error's ``msg`` (or ``"invalid"`` when pydantic reports none). The
    caller decides whether to keep the typed model or ``.model_dump()`` it.
    """
    if model is None:
        return dict(raw)
    from pydantic import ValidationError

    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise on_error(exc.errors()[0]["msg"] if exc.errors() else "invalid") from exc


__all__ = ["validate_params"]
