"""Tier 1 / 2 — verify M10.4c decorators register correctly and
their kernels delegate to the shared helpers in ``_kernels.py``.

These tests don't exercise the worker (that's covered by
``test_indicator_worker_m10_4a.py``) — they verify each decorator
declaration is well-formed and the per-decorator kernel returns
the helper's output unchanged for representative inputs.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ghsci.indicators import indicator_registry

pytestmark = pytest.mark.unit


def _rows(batch: Any) -> list[Any]:
    """A batch's elements as rows (``feature_id``, ``value``)."""
    return [
        SimpleNamespace(feature_id=fid, value=value)
        for fid, value in zip(batch.feature_ids, batch.values, strict=True)
    ]


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


@dataclass
class _Row:
    feature_id: Any
    value_numeric: float | None
    attribute_key: str = ""
    value_json: Any | None = None
    value_type: str = "numeric"


def _fid(label: str) -> UUID:
    return UUID(int=hash(label) & ((1 << 128) - 1))


def _all_slugs() -> set[str]:
    # Force a fresh import that re-registers the builtins (the
    # autouse fixture wipes them between tests).
    indicator_registry._kernels.clear()  # noqa: SLF001
    import importlib

    import ghsci.indicators.builtins._rollups as rollups
    import ghsci.indicators.builtins.access_scores as access_scores
    import ghsci.indicators.builtins.accessibility as accessibility
    import ghsci.indicators.builtins.city_profile as city_profile
    import ghsci.indicators.builtins.composites as composites
    import ghsci.indicators.builtins.green_space as green_space
    import ghsci.indicators.builtins.grid_accessibility as grid_accessibility
    import ghsci.indicators.builtins.urban_heat as urban_heat

    for module in (
        accessibility,
        access_scores,
        composites,
        grid_accessibility,
        rollups,
        city_profile,
        green_space,
        urban_heat,
    ):
        importlib.reload(module)
    return {s.slug for s in indicator_registry.all_specs()}


# ---- kernel-shape sanity (no worker plumbing) -----------------------


def test_family_3_walkability_uses_component_aliases_default() -> None:
    """End-to-end at the kernel level — verify the decorator wires
    component_aliases through correctly. Uses the default
    same-named mapping."""
    _all_slugs()
    kernel = indicator_registry.get("sp_walkability_index")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    # reference="benchmark": z vs the supplied 25-city reference (the default
    # "within_city" would z a single point against its own mean/sd → 0).
    params = spec.parameters_model(reference="benchmark")
    inputs = {
        "pop_density": [_Row(_fid("sp"), 12.0)],
        "intersection_density": [_Row(_fid("sp"), 140.0)],
        "daily_living": [_Row(_fid("sp"), 0.7)],
        "benchmark": [
            _Row(
                feature_id=_fid("b"),
                value_numeric=None,
                value_type="object",
                value_json={
                    "pop_density": {"mean": 10.0, "sd": 2.0},
                    "intersection_density": {"mean": 100.0, "sd": 20.0},
                    "daily_living": {"mean": 0.5, "sd": 0.1},
                },
            ),
        ],
    }
    rows = _rows(kernel(None, inputs, params))
    # z = (12-10)/2 + (140-100)/20 + (0.7-0.5)/0.1 = 1+2+2 = 5
    assert rows[0].value == pytest.approx(5.0)


# ---- implementation_ref resolvability (round-1 codex finding) -------


def test_every_spec_implementation_ref_resolves_to_a_callable() -> None:
    """Every registered indicator's ``implementation_ref`` (the
    dotted ``module:qualname`` the decorator stamps on the spec)
    must point at an importable callable. Without this, the catalog
    projection cannot round-trip — a downstream consumer that reads
    ``indicator_definition.implementation_ref`` from the synced
    table and tries to resolve the kernel will fail.

    This catches the manifest-factory closure trap: a kernel
    defined inside a factory function ends up with a qualname like
    ``_make.<locals>._kernel`` that ``getattr`` cannot resolve from
    the module.
    """
    import importlib

    _all_slugs()
    for spec in indicator_registry.all_specs():
        ref = spec.implementation_ref
        module_path, _, qualname = ref.partition(":")
        assert module_path and qualname, (
            f"indicator {spec.slug!r}: malformed implementation_ref={ref!r}"
        )
        module = importlib.import_module(module_path)
        # Walk the qualname dotted path (single-level for the v1
        # catalog; nested would still resolve via getattr chain).
        obj: Any = module
        for part in qualname.split("."):
            assert hasattr(obj, part), (
                f"indicator {spec.slug!r}: implementation_ref={ref!r} "
                f"is not importable — {part!r} not found on "
                f"{getattr(obj, '__name__', obj)!r}"
            )
            obj = getattr(obj, part)
        assert callable(obj), (
            f"indicator {spec.slug!r}: implementation_ref={ref!r} "
            f"resolved to non-callable {obj!r}"
        )
