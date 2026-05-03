"""Assertion helpers enforcing architectural invariants in tests.

Per `docs/architecture/15_TESTING.md` "Conventions across all tiers"
and `06_CANONICAL_DATA_MODEL.md` "Value-column-union invariant".

Each assertion encodes one architectural rule. Importing them from a
single module keeps invariants enforceable from one place: if the rule
changes, the assertion changes, and every test that relies on it
updates uniformly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any


def assert_result_rows(
    rows: Iterable[Any],
    expected: Iterable[Any],
    *,
    tolerance: float = 1e-9,
) -> None:
    """Assert two `IndicatorResultRow` iterables match.

    Compares row-by-row using the indicator's declared `value_type`:
    - numeric/integer → ``abs(actual - expected) <= tolerance``
    - boolean/text/categorical → strict equality
    - object/array/json → deep equality

    Asserts row counts match exactly. Order-insensitive when result_grain
    permits (caller-controlled via the ``expected`` iterable's order).
    """
    raise NotImplementedError(
        "assert_result_rows ships in M3 (IndicatorResultRow lands with "
        "the indicator-catalog migration)."
    )


def assert_fingerprint_deterministic(
    kernel: Callable[..., Any],
    inputs: Any,
    params: dict[str, Any],
) -> None:
    """Run ``kernel`` twice with the same inputs; assert byte-identical
    result rows AND identical input-fingerprint hashes.

    Catches hidden non-determinism early. The duplicate-run guard in
    `06_CANONICAL_DATA_MODEL.md` "Concurrency / duplicate-run guard"
    relies on this property at runtime.
    """
    raise NotImplementedError(
        "assert_fingerprint_deterministic ships in M5 (worker + "
        "input_fingerprint computation lands with the population slice)."
    )


def assert_value_type_conformance(
    rows: Iterable[Any],
    declared_value_type: str,
) -> None:
    """Assert every row in ``rows`` populates exactly the value column
    declared by ``value_type``, with the others NULL.

    Per the value-column-union invariant in
    `06_CANONICAL_DATA_MODEL.md` "Value-column-union invariant":

    - ``numeric``/``integer``/``boolean`` → ``value_numeric`` populated.
    - ``text``/``categorical`` → ``value_text`` populated.
    - ``object``/``array`` → ``value_json`` populated.

    A backend or kernel that violates this is a bug.
    """
    raise NotImplementedError(
        "assert_value_type_conformance ships in M3 (IndicatorResult "
        "value-column-union invariant lands with the indicator-catalog "
        "migration)."
    )
