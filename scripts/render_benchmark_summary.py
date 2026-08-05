"""Render a pytest-benchmark JSON file as a Markdown summary table.

Usage::

    python3 scripts/render_benchmark_summary.py reports/benchmarks/<file>.json

Writes the rendered table to ``reports/benchmarks/summary.md`` and
echoes it to stdout for quick eyeball comparisons.

The renderer cares only about the ``extra_info`` fields that
``tests/perf/test_indicator_benchmarks.py`` attaches: slug, category,
computation_kind, result_grain, result_rows, peak_kb, dataset
dimensions. Plus the standard pytest-benchmark stats (mean, median,
stddev, rounds).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from _markdown_table import Column, markdown_table


def _row(b: dict[str, Any]) -> dict[str, Any]:
    stats = b.get("stats", {})
    extra = b.get("extra_info", {}) or {}
    return {
        "slug": extra.get("slug") or b.get("name", "?"),
        "category": extra.get("category", "?"),
        "kind": extra.get("computation_kind", "?"),
        "grain": extra.get("result_grain", "?"),
        "mean_ms": round((stats.get("mean") or 0.0) * 1000, 2),
        "median_ms": round((stats.get("median") or 0.0) * 1000, 2),
        "min_ms": round((stats.get("min") or 0.0) * 1000, 2),
        "rounds": stats.get("rounds", 0),
        "rows": extra.get("result_rows", 0),
        "peak_kb": extra.get("peak_kb", 0),
    }


_COLUMNS = (
    Column("Slug", "slug"),
    Column("Category", "category"),
    Column("Kind", "kind"),
    Column("Grain", "grain"),
    Column("mean (ms)", "mean_ms", numeric=True),
    Column("median (ms)", "median_ms", numeric=True),
    Column("min (ms)", "min_ms", numeric=True),
    Column("rows", "rows", numeric=True),
    Column("peak (kB)", "peak_kb", numeric=True),
)


def _format(rows: list[dict[str, Any]], meta: dict[str, Any]) -> str:
    rows_sorted = sorted(rows, key=lambda r: r["mean_ms"], reverse=True)
    table = markdown_table(rows_sorted, _COLUMNS)
    scale_hint = ""
    for b in rows_sorted:
        # extra_info on any one row carries dataset dimensions.
        # We pull the first non-zero one.
        if isinstance(b, dict):
            ds_scale = b.get("dataset_scale")
            if ds_scale:
                scale_hint = f"Scale: **{ds_scale}** — "
                break
    header_line = (
        f"# Indicator benchmark — {meta.get('machine_info', {}).get('node', 'local')}\n\n"
        f"{scale_hint}runtime {meta.get('datetime', 'unknown')} "
        f"({meta.get('commit_info', {}).get('id', 'no-commit')[:10]})\n\n"
        f"Total indicators: **{len(rows_sorted)}**. Sorted by mean time descending.\n\n"
    )
    return header_line + table


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    src = Path(argv[1]).resolve()
    if not src.is_file():
        print(f"input file not found: {src}", file=sys.stderr)
        return 2
    payload = json.loads(src.read_text())
    benchmarks = payload.get("benchmarks", [])
    if not benchmarks:
        print("no benchmarks in JSON — nothing to render", file=sys.stderr)
        return 1
    rows = [_row(b) for b in benchmarks]
    # Pull dataset_scale onto each row from extra_info so the format
    # helper can pick a representative scale tag for the header.
    for r, b in zip(rows, benchmarks, strict=False):
        r["dataset_scale"] = (b.get("extra_info") or {}).get("dataset_scale")
    rendered = _format(rows, payload)
    out = src.parent / "summary.md"
    out.write_text(rendered)
    print(rendered)
    print(f"\n(written to {out})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
