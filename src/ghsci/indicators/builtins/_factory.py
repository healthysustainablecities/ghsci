"""Register a family of indicators from a spec table.

Every Family-1/2-gc/4/5 builtin is a *table* of near-identical composite
indicators that delegate to one shared kernel body — the per-row variation lives
in the ``@indicator`` metadata, not the kernel. Each file used to hand-roll the
same ~25-line ``_make`` plumbing: define a per-slug closure, stamp its
``__module__`` / ``__name__`` / ``__qualname__``, install it at module scope via
``globals()[slug]`` (so the decorator's ``implementation_ref =
f"{fn.__module__}:{fn.__qualname__}"`` resolves to an importable attribute), then
decorate. ``register_from_table`` is that plumbing, once.

A builtin file collapses to: a spec table, a ``build_kwargs(row) -> dict`` that
returns the ``indicator(...)`` keyword arguments, the shared kernel body, and one
``register_from_table`` call. The ``__legacy`` twins stay separate files/tables
(distinct formulas) — this dedups the *plumbing*, not the formulas.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable
from typing import Any

from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import IndicatorContext, IndicatorResultRow

# A kernel body: the shared ``(ctx, inputs, params) -> rows`` all rows of one
# table delegate to.
KernelBody = Callable[
    [IndicatorContext, dict[str, Any], Any], Iterable[IndicatorResultRow]
]


def register_from_table(
    table: Iterable[Any],
    build_kwargs: Callable[[Any], dict[str, Any]],
    body: KernelBody,
    *,
    module: str,
) -> tuple[Any, ...]:
    """Register one composite indicator per ``table`` row and return the tuple of
    decorated kernels.

    For each row: build the ``indicator(...)`` kwargs via ``build_kwargs(row)``
    (must include ``"slug"``), wrap ``body`` in a per-slug kernel installed as
    ``module``'s attribute named for the slug (so the decorator's
    ``implementation_ref`` round-trips to an importable ref), then decorate it.
    ``module`` is the calling module's ``__name__``.
    """
    target = sys.modules[module]
    registered: list[Any] = []
    for row in table:
        kwargs = build_kwargs(row)
        slug = kwargs["slug"]

        # A fresh per-slug wrapper so each slug is its own importable attribute.
        # ``body`` is a parameter (constant across the loop), so the closure has
        # no loop-variable late-binding hazard.
        def _kernel(
            ctx: IndicatorContext,
            inputs: dict[str, Any],
            params: Any,
        ) -> Iterable[IndicatorResultRow]:
            return body(ctx, inputs, params)

        _kernel.__module__ = module
        _kernel.__name__ = slug
        _kernel.__qualname__ = slug
        target.__dict__[slug] = _kernel
        registered.append(indicator(**kwargs)(_kernel))
    return tuple(registered)


__all__ = ["register_from_table"]
