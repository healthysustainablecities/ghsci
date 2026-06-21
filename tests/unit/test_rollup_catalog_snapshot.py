"""Catalog contract guard for the rollup-generation refactor.

The grid/region rollup indicators (Family 2-gc / 4 / 5) were collapsed from three
hand-maintained tables into one generated ``_rollups.py`` registry (a rollup is a
*derived indicator* — the finer grain aggregated up). This test pins the **public
catalog contract** so that refactor — and any future edit to the rollup table —
cannot silently change a published slug, grain, unit, input, or dependency.

The baseline (``rollup_catalog_baseline.json``) was captured from the registry
*before* the refactor. The projection deliberately EXCLUDES:

- ``implementation_ref`` — ``f"{module}:{qualname}"``; moving a kernel between
  modules (grid_aggregations → _rollups) changes it legitimately. Not a contract.
- ``synced_at`` — a wall-clock timestamp.

Everything else (slug, name, description, category, grain, unit, valid range,
params schema, every input incl. alias, every dependency) must be byte-identical.
Regenerate the baseline ONLY for an intentional catalog change:

    .venv/bin/python tests/unit/test_rollup_catalog_snapshot.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators.registry import indicator_registry

_BASELINE = Path(__file__).with_name("rollup_catalog_baseline.json")


def project_manifest() -> dict[str, Any]:
    """Project the registry's catalog manifest to its contract-bearing fields.

    Stable, order-independent, and free of the two volatile/internal fields
    (``implementation_ref``, ``synced_at``)."""
    m = indicator_registry.to_manifest()

    defs: dict[str, Any] = {}
    for d in m.definitions:
        defs[d.slug] = {
            "name": d.name,
            "description": d.description,
            "category": d.category,
            "version": d.version,
            "status": d.status,
            "computation_kind": d.computation_kind,
            "result_grain": d.result_grain,
            "applies_to": sorted(d.applies_to),
            "value_type": d.value_type,
            "unit": d.unit,
            "valid_min": d.valid_min,
            "valid_max": d.valid_max,
            "aggregation_method": d.aggregation_method,
            "parameters_json": d.parameters_json,
            "materializations_json": d.materializations_json,
            "metadata_json": d.metadata_json,
        }

    inputs: dict[str, list[dict[str, Any]]] = {}
    for i in m.inputs:
        inputs.setdefault(i.indicator_slug, []).append(
            {
                "input_alias": i.input_alias,
                "input_kind": i.input_kind,
                "required": i.required,
                "feature_type_slug": i.feature_type_slug,
                "observation_attribute_key": i.observation_attribute_key,
                "dependency_indicator_slug": i.dependency_indicator_slug,
                "asset_role": i.asset_role,
                "cardinality": i.cardinality,
                "filters_json": i.filters_json,
                "metadata_json": i.metadata_json,
            }
        )
    for rows in inputs.values():
        rows.sort(key=lambda r: r["input_alias"])

    deps: dict[str, list[dict[str, Any]]] = {}
    for dep in m.dependencies:
        deps.setdefault(dep.indicator_slug, []).append(
            {
                "depends_on_slug": dep.depends_on_slug,
                "dependency_role": dep.dependency_role,
                "weight": dep.weight,
                "metadata_json": dep.metadata_json,
            }
        )
    for rows in deps.values():
        rows.sort(key=lambda r: (r["dependency_role"], r["depends_on_slug"]))

    return {"defs": defs, "inputs": inputs, "deps": deps}


def test_catalog_contract_unchanged() -> None:
    """The full catalog contract is byte-identical to the committed baseline."""
    baseline = json.loads(_BASELINE.read_text())
    current = json.loads(json.dumps(project_manifest()))  # normalize tuples→lists

    # Slug roster first — clearest failure message if a slug is added/dropped.
    assert sorted(current["defs"]) == sorted(baseline["defs"]), (
        "indicator slug roster changed"
    )
    # Then per-section deep equality.
    assert current == baseline, "catalog contract drifted from baseline"


def test_rollup_invariants() -> None:
    """Every declared rollup wires to a registered base of the correct finer grain
    (grid_cell rolls up sample_point; region rolls up grid_cell)."""
    from ghsci.indicators.builtins._rollups import ROLLUPS

    specs = {s.slug: s for s in indicator_registry.all_specs()}
    finer = {"grid_cell": "sample_point", "region": "grid_cell"}
    for r in ROLLUPS:
        assert r.base_slug in specs, f"{r.slug}: base {r.base_slug!r} not registered"
        assert specs[r.base_slug].result_grain == finer[r.to_grain], (
            f"{r.slug}: base {r.base_slug!r} grain "
            f"{specs[r.base_slug].result_grain!r} != {finer[r.to_grain]!r}"
        )
        assert r.slug in specs, f"{r.slug}: not registered"
        assert specs[r.slug].result_grain == r.to_grain


if __name__ == "__main__":
    _BASELINE.write_text(
        json.dumps(project_manifest(), indent=2, sort_keys=True) + "\n"
    )
    print(f"wrote baseline: {_BASELINE} ({len(project_manifest()['defs'])} specs)")
