"""The phase registry.

Adding a phase must not require scheduler changes (ADR 0003, acceptance 27), so
the scheduler asks this module what exists and in what order rather than
branching on phase names.

Two things are deliberately separated:

* **Definition** — key, ordering, dependencies, availability. This is what a
  workflow pins into ``workflow_runs.workflow_definition_json`` at creation, so
  a resumed workflow plans the phases it was created with even if the registry
  has since changed.
* **Implementation** — the planner, launcher, fingerprint and output validator.
  These are Python callables and cannot be serialized into a workflow row, so
  they are resolved by the composite key ``(phase_key, phase_version)``
  (ADR D11). The rule that makes this safe: never change the behaviour of an
  existing ``(key, version)``; any output-affecting change is a version bump.

The same version bump is the fingerprint's invalidation knob (ADR D10), which
is why the raw Git SHA is *not* fingerprint material — including it would
invalidate every project on every deployment, whereas a bump is a decision
someone makes on purpose.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from ghsci._hashing import canonical_json


class PhasePlanner(Protocol):
    """Produce the task DAG for one phase run."""

    def __call__(self, **kwargs: Any) -> Any: ...


class PhaseLauncher(Protocol):
    """Start execution of a planned phase."""

    def __call__(self, **kwargs: Any) -> Any: ...


class PhaseFingerprint(Protocol):
    """Compute a phase's input fingerprint from the pinned config."""

    def __call__(self, **kwargs: Any) -> str: ...


class PhaseOutputValidator(Protocol):
    """Certify that a phase's declared required outputs exist."""

    def __call__(self, **kwargs: Any) -> Any: ...


class RegistryError(Exception):
    """The registry is not usable as configured."""


class UnknownPhaseError(RegistryError):
    code = "unknown_phase"


class PhaseImplementationUnavailableError(RegistryError):
    """A workflow references a ``(key, version)`` this build cannot supply.

    Raised at startup rather than when the phase is reached: a workflow that
    cannot be resumed should stop the process from claiming it can, not fail
    fifteen minutes into a run.
    """

    code = "phase_implementation_unavailable"


@dataclass(frozen=True)
class PhaseDefinition:
    """One phase, at one implementation version."""

    key: str
    version: int
    display_name: str
    display_order: int
    depends_on: tuple[str, ...] = ()
    planner: PhasePlanner | None = None
    launcher: PhaseLauncher | None = None
    fingerprint: PhaseFingerprint | None = None
    output_validator: PhaseOutputValidator | None = None
    available: bool = True
    unavailable_reason: str | None = None
    # True when a run rewrites the project's shared canonical store IN PLACE,
    # rather than publishing a new versioned output. Such a run that stops part-way
    # leaves state the previously published output no longer describes. Not part of
    # the pinned definition entry: it is a property of the implementation, read from
    # the registry at execution time like the callables.
    rewrites_canonical_state: bool = False

    @property
    def implementation_key(self) -> tuple[str, int]:
        return (self.key, self.version)

    def as_definition_entry(self) -> dict[str, Any]:
        """The serializable half — what a workflow pins.

        Callables are deliberately absent: they are resolved from the registry
        by ``(key, version)`` at execution time, and a definition that pretended
        to carry them would be a definition that cannot round-trip through JSON.
        """

        return {
            "key": self.key,
            "version": self.version,
            "display_name": self.display_name,
            "display_order": self.display_order,
            "depends_on": list(self.depends_on),
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
        }


@dataclass(frozen=True)
class PhaseRegistry:
    """An ordered, validated set of phase definitions."""

    phases: tuple[PhaseDefinition, ...]
    _by_key: dict[str, PhaseDefinition] = field(default_factory=dict, repr=False)
    _by_implementation: dict[tuple[str, int], PhaseDefinition] = field(
        default_factory=dict, repr=False
    )

    @classmethod
    def build(cls, phases: Iterable[PhaseDefinition]) -> PhaseRegistry:
        """Validate and order ``phases``, or raise :class:`RegistryError`.

        Validation happens once, here, so the scheduler never has to defend
        against a malformed registry at dispatch time.
        """

        ordered = tuple(sorted(phases, key=lambda p: p.display_order))
        registry = cls(
            phases=ordered,
            _by_key={p.key: p for p in ordered},
            _by_implementation={p.implementation_key: p for p in ordered},
        )
        registry.validate()
        return registry

    # --- Validation -------------------------------------------------

    def validate(self) -> None:
        keys = [p.key for p in self.phases]
        duplicates = {k for k in keys if keys.count(k) > 1}
        if duplicates:
            raise RegistryError(f"duplicate phase keys: {sorted(duplicates)}")

        for phase in self.phases:
            for dependency in phase.depends_on:
                if dependency not in self._by_key:
                    raise RegistryError(
                        f"phase {phase.key!r} depends on unknown phase {dependency!r}"
                    )
            # Ordering has to agree with dependencies, or "run the earliest
            # non-current phase through the target" would select a phase before
            # something it needs.
            #
            # This is also the cycle check, which is why there isn't a separate
            # one: every dependency must come STRICTLY earlier, so a cycle would
            # need display_order to increase all the way around and back to
            # where it started. Equal orders are rejected for the same reason.
            for dependency in phase.depends_on:
                if self._by_key[dependency].display_order >= phase.display_order:
                    raise RegistryError(
                        f"phase {phase.key!r} is ordered at or before its "
                        f"dependency {dependency!r}, so the graph is not a DAG"
                    )
            if phase.available:
                missing = [
                    name
                    for name in (
                        "planner",
                        "launcher",
                        "fingerprint",
                        "output_validator",
                    )
                    if getattr(phase, name) is None
                ]
                if missing:
                    raise RegistryError(
                        f"available phase {phase.key!r} is missing {sorted(missing)}"
                    )
            elif not phase.unavailable_reason:
                raise RegistryError(
                    f"unavailable phase {phase.key!r} must state a reason — the UI "
                    "shows it verbatim"
                )

    # --- Lookup -----------------------------------------------------

    def get(self, key: str, *, version: int | None = None) -> PhaseDefinition:
        """Resolve a phase, optionally pinned to an implementation version."""

        if version is None:
            phase = self._by_key.get(key)
            if phase is None:
                raise UnknownPhaseError(key)
            return phase
        phase = self._by_implementation.get((key, version))
        if phase is None:
            raise PhaseImplementationUnavailableError(
                f"no implementation for phase {key!r} version {version}"
            )
        return phase

    def keys(self) -> tuple[str, ...]:
        return tuple(p.key for p in self.phases)

    # --- Graph ------------------------------------------------------

    def descendants(self, key: str) -> tuple[str, ...]:
        """Every phase that transitively depends on ``key``, in order.

        This is the invalidation closure: publishing ``key`` marks exactly these
        stale. One implementation for both the live registry and a pinned
        definition — the two paths must never diverge on what goes stale.
        """

        self.get(key)
        return self.pinned_descendants(self.definition_document(), key)

    def prerequisites(self, key: str) -> tuple[str, ...]:
        """Every phase ``key`` transitively depends on, in order."""

        phase = self.get(key)
        found: set[str] = set()
        stack = list(phase.depends_on)
        while stack:
            current = stack.pop()
            if current in found:
                continue
            found.add(current)
            stack.extend(self._by_key[current].depends_on)
        return tuple(p.key for p in self.phases if p.key in found)

    # --- Pinning ----------------------------------------------------

    def definition_document(self) -> dict[str, Any]:
        """The canonical document a workflow pins at creation."""

        return {"phases": [p.as_definition_entry() for p in self.phases]}

    def definition_hash(self) -> str:
        """Hash of :meth:`definition_document`.

        Canonical JSON so the hash depends on the registry's content and not on
        dict ordering; sha256 to match every other digest in the codebase.
        """

        import hashlib

        return hashlib.sha256(
            canonical_json(self.definition_document()).encode("utf-8")
        ).hexdigest()

    def assert_can_resume(self, pinned: dict[str, Any]) -> None:
        """Check that this build can execute a workflow pinned to ``pinned``.

        Called at startup for every non-terminal workflow. A completed workflow
        is never checked: reading history must not require the code that
        produced it (ADR D11).
        """

        for entry in pinned.get("phases", []):
            if not entry.get("available", True):
                continue
            self.get(entry["key"], version=entry["version"])

    @staticmethod
    def pinned_descendants(pinned: dict[str, Any], key: str) -> tuple[str, ...]:
        """Descendants from an immutable workflow definition, in pinned order."""

        entries = list(pinned.get("phases", []))
        keys = {entry.get("key") for entry in entries}
        if key not in keys:
            raise UnknownPhaseError(key)
        found: set[str] = set()
        changed = True
        while changed:
            changed = False
            for entry in entries:
                candidate = entry.get("key")
                if candidate == key or candidate in found:
                    continue
                dependencies = entry.get("depends_on", [])
                if any(dep == key or dep in found for dep in dependencies):
                    found.add(candidate)
                    changed = True
        return tuple(entry["key"] for entry in entries if entry.get("key") in found)


# --- The v1 registry -------------------------------------------------

# A phase built without an implementation is declared but not runnable, which
# the availability flag states honestly (the app wires all three; tests build
# registries without some).
REPORT_UNAVAILABLE_REASON = "Report generation is not implemented in this version."


def build_default_registry(
    *,
    data_preparation: dict[str, Any] | None = None,
    indicator_computation: dict[str, Any] | None = None,
    report_generation: dict[str, Any] | None = None,
) -> PhaseRegistry:
    """The v1 phase graph.

    Implementations are injected rather than imported so this module stays free
    of the orchestrator, and so tests can build a registry without dragging in
    DuckDB.
    """

    return PhaseRegistry.build(
        [
            PhaseDefinition(
                key="data_preparation",
                version=1,
                display_name="Data preparation",
                display_order=100,
                depends_on=(),
                # Loaders commit one by one into the canonical store.
                rewrites_canonical_state=True,
                available=data_preparation is not None,
                unavailable_reason=(
                    None
                    if data_preparation is not None
                    else "Data preparation implementation is not wired yet."
                ),
                **(data_preparation or {}),
            ),
            PhaseDefinition(
                key="indicator_computation",
                version=1,
                display_name="Indicator computation",
                display_order=200,
                depends_on=("data_preparation",),
                available=indicator_computation is not None,
                unavailable_reason=(
                    None
                    if indicator_computation is not None
                    else "Indicator computation implementation is not wired yet."
                ),
                **(indicator_computation or {}),
            ),
            PhaseDefinition(
                key="report_generation",
                version=1,
                display_name="Report generation",
                display_order=300,
                depends_on=("indicator_computation",),
                available=report_generation is not None,
                unavailable_reason=(
                    None if report_generation is not None else REPORT_UNAVAILABLE_REASON
                ),
                **(report_generation or {}),
            ),
        ]
    )


__all__ = [
    "REPORT_UNAVAILABLE_REASON",
    "PhaseDefinition",
    "PhaseImplementationUnavailableError",
    "PhaseRegistry",
    "RegistryError",
    "UnknownPhaseError",
    "build_default_registry",
]
