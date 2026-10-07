"""Compute-intermediate result sets: computed, consumed, never persisted.

Fifteen of the catalog's indicators report at ``sample_point`` grain — the five
distance producers, their five access scores, the two neighbourhood densities,
and the three composites. On a metro-scale project they are 85–93 % of every
row in ``curated.indicator_result`` (London: 66.5 M of 74.3 M) and **not one of
them is a portal object**: :data:`~ghsci.indicators.metrics.PORTAL_GRAINS` is
``(grid_cell, region)``, no baked tile carries a sample-grain attribute, and the
published data dictionary reports at city and grid scale only. They exist to
feed the four grid rollups that terminate their chains.

So the rows are written, read once by the rollup that consumes them, and never
looked at again. This module makes that lifecycle explicit: a sample-grain
indicator still runs, still validates every value against its declared contract,
still opens and completes a result_set with a full lineage — it just holds its
values in this run-scoped store instead of writing 4.4 M rows to disk for a
single downstream reader.

**What is deliberately unchanged**: every kernel, every declared dependency
edge, every value. This is a persistence decision, not a science one, so it
needs no methodology version and applies identically under ``legacy_v0`` and
``v1``.

Two properties make it safe:

- *Fail-closed.* A consumer that asks for values this store does not hold gets
  an exception, never an empty container. An empty upstream would silently
  produce a plausible-looking wrong number.
- *Lazy recompute.* A repeat run reuses the whole DAG through the worker's
  duplicate guard, so the values are never asked for. When only a *downstream*
  changed (new grid geometry, re-derived containment), the guard still short-
  circuits the producer — the store then holds a thunk that recomputes the
  kernel on demand. Nothing recomputes unless a real consumer needs it.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.metrics import PORTAL_GRAINS
from ghsci.storage.interfaces.indicator_result import EPHEMERAL_GRAIN_LINEAGE_KEY

EPHEMERAL_LINEAGE_KEY = EPHEMERAL_GRAIN_LINEAGE_KEY
"""Marks a completed result_set as rowless-by-design, naming the grain.

Stamped into ``lineage_json`` so the fact survives the process that produced it:
a later run's resolver, the values API, and an operator reading the ledger can
all tell "this intermediate was not persisted" from "this indicator produced
nothing", which are otherwise the same empty row set. The literal lives on the
storage interface (single source of truth) because the retention prune stamps
it too."""

_OVERRIDE_ENV = "GHSCI_PERSIST_SAMPLE_GRAIN"


def persist_sample_grain_override() -> bool:
    """True when the operator asked for compute intermediates on disk anyway.

    Research use (auditing a per-point distance distribution, comparing against
    the legacy tool's sample-point CSV) legitimately wants the rows. An env
    var rather than a config field: it changes nothing about the project's
    identity or its results, only how much of the working set is kept.

    Read fresh on every call, and deliberately NOT part of any fingerprint —
    which means it must not be changed while a run is in flight, or two
    indicators of the same phase will disagree about whether their grain is
    durable. Turning it on between runs is fine: a set already written rowless
    stays rowless, and its consumers still get the rebuild hook (see the
    duplicate-guard branch in ``worker.py``).
    """
    return os.environ.get(_OVERRIDE_ENV, "").strip().lower() in {"1", "true", "yes"}


def ephemeral_slugs_to_grain() -> dict[str, str]:
    """slug → grain for every compute-intermediate (non-portal-grain) indicator.

    The retention prune's input (``prune_result_history``). Computed from the
    publication rule directly — deliberately NOT via :func:`is_ephemeral_spec` —
    because the ``GHSCI_PERSIST_SAMPLE_GRAIN`` research override changes what
    new runs *write* and must not change what an explicit reclaim *removes*.
    The automatic post-publish prune is the one caller that honours the
    override: while it is on, that prune passes an empty map instead
    (``Orchestrator._prune_superseded_results``).
    """
    from ghsci.indicators import indicator_registry

    return {
        spec.slug: spec.result_grain
        for spec in indicator_registry.all_specs()
        if spec.result_grain not in PORTAL_GRAINS
    }


def is_ephemeral_spec(spec: IndicatorSpec) -> bool:
    """Whether this indicator's results are a compute intermediate.

    The predicate is the publication rule itself — a grain the portal does not
    expose — not a slug list. A new sample-grain indicator is ephemeral the day
    it is authored, and promoting a grain to the portal makes its results
    durable with no edit here.
    """
    if persist_sample_grain_override():
        return False
    return spec.result_grain not in PORTAL_GRAINS


class EphemeralValuesUnavailableError(RuntimeError):
    """A consumer asked for intermediate values this run cannot produce."""


class RunScopedEphemeralResults:
    """Per-run values (or the means to recompute them) for rowless result sets.

    Keyed by result_set id, which is what the resolver has in hand after
    finding the upstream set — and which changes whenever a producer genuinely
    re-runs, so a stale entry cannot be served for a new set.

    Values are ``dict[FeatureId, float | None]``: the same shape
    ``IndicatorResultRepository.list_values_for_set(include_nulls=True)``
    returns, because that is what replaced it. The run-scoped input cache
    already held a dict this size for every composite input, so keeping it here
    instead of re-reading it from disk is memory-neutral.
    """

    def __init__(self) -> None:
        self._values: dict[str, dict[Any, float | None]] = {}
        self._thunks: dict[str, Callable[[], dict[Any, float | None]]] = {}
        self._guard = threading.Lock()
        # Single-flight per result_set, the same shape RunScopedInputCache uses:
        # sibling indicators of one phase run concurrently, so two consumers can
        # reach the same reused intermediate at the same moment. Without this
        # they both force the thunk and both pay for a full re-run of the
        # producer's kernel — a bounded Dijkstra, for the second one to throw
        # its answer away.
        self._flights: dict[str, threading.Lock] = {}

    def put(self, result_set_id: Any, values: dict[Any, float | None]) -> None:
        with self._guard:
            self._values[str(result_set_id)] = values
            self._thunks.pop(str(result_set_id), None)

    def put_thunk(
        self, result_set_id: Any, thunk: Callable[[], dict[Any, float | None]]
    ) -> None:
        """Register how to rebuild values that were never computed this run.

        Called when the duplicate guard hands back an already-succeeded rowless
        set. The thunk is forced only if a consumer actually resolves this
        upstream, so the common case — the whole chain reused — pays nothing.
        """
        with self._guard:
            if str(result_set_id) not in self._values:
                self._thunks[str(result_set_id)] = thunk

    def has(self, result_set_id: Any) -> bool:
        with self._guard:
            key = str(result_set_id)
            return key in self._values or key in self._thunks

    def values_for(self, result_set_id: Any, *, slug: str) -> dict[Any, float | None]:
        """The intermediate's values, recomputing them if that is what it takes.

        Raises rather than returning an empty mapping: an ephemeral result_set
        whose values this run can neither hold nor rebuild is a broken
        assumption, and the consumer would otherwise average zero rows into a
        confident, wrong grid cell.
        """
        key = str(result_set_id)
        with self._guard:
            cached = self._values.get(key)
            if cached is not None:
                return cached
            if key not in self._thunks:
                raise EphemeralValuesUnavailableError(
                    f"indicator {slug!r} has a rowless (compute-intermediate) "
                    f"result_set {key} whose values are not available in this "
                    "run and cannot be recomputed here. Re-run the indicator "
                    "phase so the producer runs alongside its consumer, or set "
                    f"{_OVERRIDE_ENV}=1 to persist sample-grain results."
                )
            flight = self._flights.setdefault(key, threading.Lock())
        # The thunk runs OUTSIDE ``_guard``: it re-enters the resolver, which
        # takes its own locks on the shared input cache, and holding the store's
        # lock across a whole kernel would serialise every other indicator's
        # reads behind it. ``flight`` is what makes that safe — the second
        # caller waits here and then finds the landed value below.
        with flight:
            with self._guard:
                landed = self._values.get(key)
                if landed is not None:
                    return landed
                thunk = self._thunks.get(key)
            if thunk is None:  # pragma: no cover - a thunk is only ever
                # replaced by its own landed value, which the check above
                # returned.
                raise EphemeralValuesUnavailableError(
                    f"indicator {slug!r}: compute-intermediate result_set {key} "
                    "lost its recompute hook while another caller held it"
                )
            computed = thunk()
            with self._guard:
                self._values[key] = computed
                self._thunks.pop(key, None)
            return computed

    def clear(self) -> None:
        with self._guard:
            self._values.clear()
            self._thunks.clear()
            self._flights.clear()


__all__ = [
    "EPHEMERAL_LINEAGE_KEY",
    "EphemeralValuesUnavailableError",
    "ephemeral_slugs_to_grain",
    "RunScopedEphemeralResults",
    "is_ephemeral_spec",
    "persist_sample_grain_override",
]
