"""Explicit compute intermediates: durable lineage, phase-scoped values.

Definitions opt into result_storage="intermediate" independently of publication
and grain. Numeric values are validated without writing per-feature rows; the
worker also validates feature identities before completion. A missing value store
fails closed. Reused historical rowless sets install lazy reconstruction hooks,
so downstream consumers recompute only when they actually need the values.

This is storage policy, not a scientific-methodology switch. The run writes
the sample-grain values it holds to the generation snapshot's per-point file
(``spatial.snapshots.SAMPLE_POINT_RESULTS_NAME``); that file, not the database,
is where they can be read after the run. An intermediate of another grain (the
grid step of land surface temperature) is in no file: after the run only the
results made from it can be read.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from ghsci.indicators.decorator import IndicatorSpec
from ghsci.storage.interfaces.indicator_result import EPHEMERAL_GRAIN_LINEAGE_KEY

EPHEMERAL_LINEAGE_KEY = EPHEMERAL_GRAIN_LINEAGE_KEY
"""Marks a completed result_set as rowless-by-design, naming the grain.

Stamped into ``lineage_json`` so the fact survives the process that produced it:
a later run's resolver, the values API, and an operator reading the ledger can
all tell "this intermediate was not persisted" from "this indicator produced
nothing", which are otherwise the same empty row set. The literal lives on the
storage interface (single source of truth) because the retention prune stamps
it too."""


def ephemeral_slugs_to_grain() -> dict[str, str]:
    """slug → grain for every explicitly declared compute intermediate.

    The retention prune's input (``prune_result_history``), and how the run
    picks the sample-grain sets it writes to the generation snapshot's
    per-point file (``spatial.snapshots``).
    """
    from ghsci.indicators import indicator_registry

    return {
        spec.slug: spec.result_grain
        for spec in indicator_registry.all_specs()
        if spec.result_storage == "intermediate"
    }


def is_ephemeral_spec(spec: IndicatorSpec) -> bool:
    """Explicit computation storage policy, independent of portal visibility."""
    return spec.result_storage == "intermediate"


class EphemeralValuesUnavailableError(RuntimeError):
    """A consumer asked for intermediate values this run cannot produce."""


class RunScopedEphemeralResults:
    """Per-run values (or the means to recompute them) for rowless result sets.

    Keyed by result_set id, which is what the resolver has in hand after
    finding the upstream set — and which changes whenever a producer genuinely
    re-runs, so a stale entry cannot be served for a new set.

    Values are ``dict[FeatureId, float | None]``: the same shape
    ``result_set_values(include_nulls=True)`` returns for a stored result. The
    run-scoped input cache already held a dict this size for every composite
    input, so keeping it here instead of re-reading it from disk is
    memory-neutral.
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

    def held_values(self) -> dict[str, dict[Any, float | None]]:
        """The values this run holds, by result-set id. Never forces a thunk:
        a reused set's values are rebuilt only for a consumer that needs them
        (the per-point file copies its column from the file that holds it)."""
        with self._guard:
            return dict(self._values)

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
                    "phase so the producer runs alongside its consumer."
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
]
