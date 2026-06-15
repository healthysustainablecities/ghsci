"""Register a family of indicators from a spec table.

Every Family-1/2-gc/4/5 builtin (and the accessibility producers) is a *table* of
near-identical indicators: the per-row variation lives in the ``@indicator``
metadata, and the kernel is either one body shared across the table or a body
that closes over per-row state. Each file used to hand-roll the same ~25-line
``_make`` plumbing: define a per-slug closure, stamp its ``__module__`` /
``__name__`` / ``__qualname__``, install it at module scope via
``globals()[slug]`` (so the decorator's ``implementation_ref =
f"{fn.__module__}:{fn.__qualname__}"`` resolves to an importable attribute), then
decorate. ``register_from_table`` is that plumbing, once.

A builtin file collapses to: a spec table, a ``build(row) -> (kwargs, body)`` that
returns the ``indicator(...)`` keyword arguments plus the kernel body for that
row, and one ``register_from_table`` call. Returning the body *per row* (rather
than as one table-wide argument) is what lets a producer close over its own state
— the per-destination ``dest`` or per-producer ``attribute_kind`` — while rows
with no variation just hand back one shared body object. The ``__legacy`` twins
stay separate files/tables (distinct formulas) — this dedups the *plumbing*, not
the formulas.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable
from typing import Any

from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import IndicatorContext, IndicatorResultRow

# A kernel body: the ``(ctx, inputs, params) -> rows`` callable an indicator
# delegates to — shared across a table's rows, or closed over per-row state.
KernelBody = Callable[
    [IndicatorContext, dict[str, Any], Any], Iterable[IndicatorResultRow]
]

# Describe one table row: the ``indicator(...)`` kwargs (must include ``"slug"``)
# plus the kernel body to run for that row.
BuildRow = Callable[[Any], tuple[dict[str, Any], KernelBody]]


def register_from_table(
    table: Iterable[Any],
    build: BuildRow,
    *,
    module: str,
) -> tuple[Any, ...]:
    """Register one indicator per ``table`` row and return the decorated kernels.

    For each row: ``build(row)`` yields the ``indicator(...)`` kwargs (incl.
    ``"slug"``) and the kernel body; the body is wrapped in a per-slug callable
    installed as ``module``'s attribute named for the slug (so the decorator's
    ``implementation_ref`` round-trips to an importable ref), then decorated.
    ``module`` is the calling module's ``__name__``.
    """
    target = sys.modules[module]
    registered: list[Any] = []
    for row in table:
        kwargs, body = build(row)
        slug = kwargs["slug"]
        kernel = _named_kernel(body, slug=slug, module=module)
        target.__dict__[slug] = kernel
        registered.append(indicator(**kwargs)(kernel))
    return tuple(registered)


def _named_kernel(body: KernelBody, *, slug: str, module: str) -> KernelBody:
    """A fresh kernel that delegates to ``body``, named for ``slug`` so it is its
    own importable module attribute. ``body`` is captured per call, so a per-row
    body (closing over loop state) binds correctly — no late-binding hazard."""

    def _kernel(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> Iterable[IndicatorResultRow]:
        return body(ctx, inputs, params)

    _kernel.__module__ = module
    _kernel.__name__ = slug
    _kernel.__qualname__ = slug
    return _kernel


__all__ = ["BuildRow", "KernelBody", "register_from_table"]
