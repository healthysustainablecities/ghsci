"""Freshness derivation and execution-scope selection.

Pure functions over the registry and the stored phase state — no database, no
clock, no I/O. That is deliberate: these two decisions are where a workflow
engine is most likely to be subtly wrong, and they are worth being able to test
exhaustively without standing anything up.

Freshness is **derived, never stored** (ADR 0003 §11). ``project_phase_state``
records what was published and what invalidated it; whether that is still
current is a comparison against the fingerprint the request implies. Storing the
answer would create a second thing to keep in sync, which is the defect this
whole model replaces — the old read model recomputed a historical fingerprint
with whatever code happened to be reading it.
"""

from __future__ import annotations

from dataclasses import dataclass

from ghsci.domain import RecomputePolicy
from ghsci.storage.interfaces.workflow import Freshness, WorkflowScope
from ghsci.workflow.registry import PhaseRegistry


class PrerequisiteStaleError(Exception):
    """A requested phase cannot run because an upstream phase is not current.

    Carries the blocking phase and the phase the caller should start from
    instead, because the server never silently broadens a request (ADR §13) —
    it explains what a broader one would have to be and lets the client decide.
    """

    code = "phase_prerequisite_stale"

    def __init__(self, *, requested_phase: str, blocking_phase: str) -> None:
        super().__init__(
            f"phase {requested_phase!r} is blocked by {blocking_phase!r}, "
            "which is not current"
        )
        self.requested_phase = requested_phase
        self.blocking_phase = blocking_phase
        # The earliest phase a `required` run would have to start from. The
        # blocking phase itself, not its ancestors: if those were also stale,
        # the blocking phase would report the earlier one instead.
        self.recommended_start_phase = blocking_phase


@dataclass(frozen=True)
class PhaseState:
    """What is known about one phase, as the selector sees it."""

    key: str
    available: bool
    # None when the phase has never published.
    stored_fingerprint: str | None = None
    # Set when an upstream phase published a newer generation.
    invalidated: bool = False
    # None when the desired fingerprint cannot be computed — an unavailable
    # phase, or one whose config subset is incomplete.
    desired_fingerprint: str | None = None


def derive_freshness(
    registry: PhaseRegistry,
    states: dict[str, PhaseState],
) -> dict[str, Freshness]:
    """Freshness for every phase in ``registry``, in registry order.

    Evaluated in dependency order so a phase can see whether its prerequisites
    came out current — which is what distinguishes "blocked" from "missing".
    """

    result: dict[str, Freshness] = {}
    for phase in registry.phases:
        state = states.get(phase.key)
        result[phase.key] = _freshness_of(registry, phase.key, state, result)
    return result


def _freshness_of(
    registry: PhaseRegistry,
    key: str,
    state: PhaseState | None,
    resolved: dict[str, Freshness],
) -> Freshness:
    definition = registry.get(key)
    if not definition.available or (state is not None and not state.available):
        return "unavailable"

    # "blocked" outranks "missing" and "stale" on purpose. All three mean the
    # phase needs to run, but blocked is the only one that also says running it
    # alone will not work, and that is the actionable fact for both the UI and
    # the prerequisite check.
    for dependency in definition.depends_on:
        if resolved.get(dependency) not in ("current", "unavailable"):
            return "blocked"

    if state is None or state.stored_fingerprint is None:
        return "missing"
    if state.invalidated:
        return "stale"
    if state.desired_fingerprint is None:
        # Nothing to compare against. Treated as stale rather than current: an
        # unanswerable question about freshness is not a yes.
        return "stale"
    if state.stored_fingerprint != state.desired_fingerprint:
        return "stale"
    return "current"


def assert_prerequisites_current(
    registry: PhaseRegistry, key: str, freshness: dict[str, Freshness]
) -> None:
    """Raise :class:`PrerequisiteStaleError` if ``key`` cannot run now.

    An *unavailable* prerequisite does not block: report generation is
    registered but unimplemented, and a phase that can never run must not
    permanently block everything after it.
    """

    for dependency in registry.prerequisites(key):
        if freshness.get(dependency) in ("current", "unavailable"):
            continue
        raise PrerequisiteStaleError(requested_phase=key, blocking_phase=dependency)


def select_phases(
    registry: PhaseRegistry,
    *,
    scope: WorkflowScope,
    target_phase: str,
    freshness: dict[str, Freshness],
    start_phase: str | None = None,
    recompute_policy: RecomputePolicy = "if_changed",
) -> tuple[str, ...]:
    """The ordered phase keys a workflow with this request should execute.

    Unavailable phases are never selected — they are visible in the timeline as
    unavailable, not planned and then skipped.
    """

    ordered = [p.key for p in registry.phases if registry.get(p.key).available]
    if target_phase not in {p.key for p in registry.phases}:
        raise ValueError(f"unknown target phase {target_phase!r}")

    # An unavailable target means "as far as you can get". The default target is
    # indicator_computation precisely because report generation is unavailable,
    # but a caller naming it explicitly should not get an empty plan.
    available_target = _last_available_at_or_before(registry, ordered, target_phase)
    if available_target is None:
        return ()
    upto = ordered[: ordered.index(available_target) + 1]

    if scope == "phase_only":
        if start_phase is None:
            raise ValueError("phase_only requires start_phase")
        return (start_phase,) if start_phase in ordered else ()

    if scope == "through_descendants":
        if start_phase is None:
            raise ValueError("through_descendants requires start_phase")
        if start_phase not in upto:
            return ()
        return tuple(upto[upto.index(start_phase) :])

    # scope == "required": from the earliest phase that needs work through the
    # target. Contiguous rather than only the non-current ones, because running
    # an earlier phase invalidates everything after it anyway — planning a gap
    # would produce a workflow that leaves its own descendants stale.
    if recompute_policy == "always":
        return tuple(upto)
    for index, key in enumerate(upto):
        if freshness.get(key) != "current":
            return tuple(upto[index:])
    return ()


def _last_available_at_or_before(
    registry: PhaseRegistry, ordered: list[str], target_phase: str
) -> str | None:
    """The furthest available phase not after ``target_phase``."""

    if target_phase in ordered:
        return target_phase
    target_order = registry.get(target_phase).display_order
    candidates = [k for k in ordered if registry.get(k).display_order < target_order]
    return candidates[-1] if candidates else None


__all__ = [
    "PhaseState",
    "PrerequisiteStaleError",
    "assert_prerequisites_current",
    "derive_freshness",
    "select_phases",
]
