"""Render the indicator roster into ``docs/architecture/11_INDICATOR_CATALOG.md``.

Usage::

    python3 scripts/gen_indicator_catalog.py           # rewrite the doc in place
    python3 scripts/gen_indicator_catalog.py --check    # non-zero if stale

The roster — slug, grain, computation kind, unit, valid range, parameter model,
declared inputs — is *data already held by the registry*. Hand-maintaining a
parallel copy in Markdown meant every new ``@indicator`` needed a second,
unenforced edit, and the tables had drifted to 52 slugs while the registry held
55. So the tables are generated between markers and the prose around them (the
methodology, the defaults, the rationale) stays hand-written, because none of
that is derivable from a spec.

Same shape as ``make dump-openapi``: a committed generated artifact, regenerated
by a make target, guarded by a test (``tests/unit/test_docs_parity.py``).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from _markdown_table import Column, markdown_table

import ghsci.indicators.builtins  # noqa: F401  — registers the builtin catalog
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    FeatureInput,
    IndicatorResultInput,
    ObservationInput,
)
from ghsci.indicators.registry import indicator_registry

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC = REPO_ROOT / "docs" / "architecture" / "11_INDICATOR_CATALOG.md"

BEGIN = "<!-- BEGIN GENERATED: indicator-roster (make gen-catalog) -->"
END = "<!-- END GENERATED: indicator-roster -->"

# Coarse-to-fine is how the pipeline is *read*, but fine-to-coarse is how it
# *runs* — sample points feed grid cells feed the region — so the roster is
# ordered by execution, and producers precede the composites that consume them.
_GRAIN_ORDER = {"sample_point": 0, "grid_cell": 1, "region": 2}
_KIND_ORDER = {"direct": 0, "composite": 1}


def _range(spec: IndicatorSpec) -> str:
    """The declared ``[valid_min, valid_max]`` window, unbounded ends as ``∞``."""
    if spec.valid_min is None and spec.valid_max is None:
        return "unbounded"
    low = "-∞" if spec.valid_min is None else _num(spec.valid_min)
    high = "∞" if spec.valid_max is None else _num(spec.valid_max)
    return f"[{low}, {high}]"


def _num(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def _input(alias: str, decl: Any) -> str:
    """One declared input in compact form: ``alias=kind:target[→grouped_by]``.

    Optional inputs are suffixed ``?`` — ``sp_access_pt_any_score`` falling back
    to OSM-only without GTFS is a catalog-level fact, not an implementation
    detail.
    """
    if isinstance(decl, IndicatorResultInput):
        target = f"result:{decl.dependency_indicator_slug}"
    elif isinstance(decl, ObservationInput):
        target = f"obs:{decl.attribute_key}@{decl.feature_type_slug}"
    elif isinstance(decl, FeatureAttributeInput):
        target = f"attr:{decl.attribute_key}@{decl.feature_type_slug}"
    elif isinstance(decl, FeatureInput):
        target = f"feature:{decl.feature_type_slug}"
    else:  # pragma: no cover — a new input kind should be named, not swallowed
        target = f"{type(decl).__name__}"
    grouped = f"→{decl.grouped_by}" if decl.grouped_by else ""
    optional = "" if decl.required else "?"
    return f"`{alias}={target}{grouped}{optional}`"


def _row(spec: IndicatorSpec) -> dict[str, Any]:
    return {
        "slug": f"`{spec.slug}`",
        "grain": spec.result_grain,
        "kind": spec.computation_kind,
        "category": spec.category,
        "unit": f"`{spec.unit}`" if spec.unit else "—",
        "range": _range(spec),
        "params": (
            f"`{spec.parameters_model.__name__}`" if spec.parameters_model else "—"
        ),
        "inputs": "<br>".join(_input(a, d) for a, d in spec.inputs.items()),
    }


_COLUMNS = (
    Column("Slug", "slug"),
    Column("Grain", "grain"),
    Column("Kind", "kind"),
    Column("Category", "category"),
    Column("Unit", "unit"),
    Column("Valid range", "range"),
    Column("Parameters", "params"),
    Column("Declared inputs", "inputs"),
)

_COUNT_COLUMNS = (
    Column("Grain", "grain"),
    Column("`direct`", "direct", numeric=True),
    Column("`composite`", "composite", numeric=True),
    Column("Total", "total", numeric=True),
)


def _counts(specs: list[IndicatorSpec]) -> str:
    rows = []
    for grain in sorted({s.result_grain for s in specs}, key=lambda g: _GRAIN_ORDER[g]):
        at_grain = [s for s in specs if s.result_grain == grain]
        direct = sum(1 for s in at_grain if s.computation_kind == "direct")
        rows.append(
            {
                "grain": f"`{grain}`",
                "direct": direct,
                "composite": len(at_grain) - direct,
                "total": len(at_grain),
            }
        )
    total_direct = sum(r["direct"] for r in rows)
    rows.append(
        {
            "grain": "**Total**",
            "direct": total_direct,
            "composite": len(specs) - total_direct,
            "total": len(specs),
        }
    )
    return markdown_table(rows, _COUNT_COLUMNS)


def render() -> str:
    """The full generated block, markers included."""
    specs = sorted(
        indicator_registry.all_specs(),
        key=lambda s: (_GRAIN_ORDER[s.result_grain], _KIND_ORDER[s.computation_kind], s.slug),
    )
    return "\n".join(
        [
            BEGIN,
            "",
            f"**{len(specs)} indicators**, all `value_type=\"numeric\"`.",
            "",
            _counts(specs),
            "",
            markdown_table([_row(s) for s in specs], _COLUMNS),
            END,
        ]
    )


def splice(doc_text: str, block: str) -> str:
    """Replace the marked region of the doc with ``block``."""
    start = doc_text.find(BEGIN)
    end = doc_text.find(END)
    if start < 0 or end < 0:
        raise SystemExit(
            f"{DOC.relative_to(REPO_ROOT)} is missing the generated-block markers "
            f"({BEGIN} … {END})"
        )
    return doc_text[:start] + block + doc_text[end + len(END) :]


def main(argv: list[str]) -> int:
    check = "--check" in argv[1:]
    current = DOC.read_text(encoding="utf-8")
    updated = splice(current, render())
    if updated == current:
        return 0
    if check:
        print(
            f"{DOC.relative_to(REPO_ROOT)} is out of date with the indicator "
            "registry. Run: make gen-catalog",
            file=sys.stderr,
        )
        return 1
    DOC.write_text(updated, encoding="utf-8")
    print(f"wrote {DOC.relative_to(REPO_ROOT)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
