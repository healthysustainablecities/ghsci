"""Render a cProfile ``.prof`` file as a by-module Markdown breakdown.

Companion to ``tests/perf/profile_indicator.py``. The .prof file
captures every call frame; this renderer groups frames by module so
the IO-vs-compute split is obvious at a glance: how much wall-clock
is in worker plumbing vs the kernel vs DuckDB vs json vs pyproj etc.

Usage::

    python3 scripts/render_profile.py reports/profiles/sp_daily_living_score.prof

Writes a sibling ``<slug>.md`` and echoes the table.
"""

from __future__ import annotations

import pstats
import sys
from collections import defaultdict
from pathlib import Path

# Buckets ordered by typical "where the cost should be" expectation;
# helps reviewers spot when a kernel pays more in worker/IO than in
# its own math.
_BUCKETS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "kernel",
        (
            "ghsci/indicators/builtins/",
            "ghsci/indicators/idl",
            "ghsci/indicators/decorator",
        ),
    ),
    (
        "worker",
        (
            "ghsci/indicators/worker",
            "ghsci/indicators/registry",
        ),
    ),
    (
        "storage/duckdb",
        (
            "ghsci/storage/duckdb/",
            "_duckdb",
            "duckdb",
        ),
    ),
    (
        "storage/memory",
        ("ghsci/storage/memory/",),
    ),
    (
        "storage/scenario",
        ("ghsci/storage/scenario",),
    ),
    (
        "storage/other",
        ("ghsci/storage/",),
    ),
    (
        "pyproj/shapely",
        ("pyproj", "shapely", "_geos", "_geometry"),
    ),
    (
        "json",
        ("json/",),
    ),
    (
        "hashlib/sha",
        ("hashlib", "_sha", "_blake"),
    ),
    (
        "uuid",
        ("uuid.py", "uuid/"),
    ),
    (
        "pydantic",
        ("pydantic/", "pydantic_core"),
    ),
)


def _bucket_for(func_label: str) -> str:
    for name, needles in _BUCKETS:
        for needle in needles:
            if needle in func_label:
                return name
    return "other"


def _render(prof_path: Path) -> str:
    stats = pstats.Stats(str(prof_path))

    # pstats.Stats.stats is a dict {(file, line, name): (cc, nc, tt, ct, callers)}
    rows = []
    for (file, line, name), record in stats.stats.items():  # type: ignore[attr-defined]
        # record: (primitive_calls, total_calls, total_time, cumulative_time, callers)
        cc, nc, tt, ct, _callers = record
        label = f"{file}:{line}({name})"
        rows.append((label, cc, nc, tt, ct))

    # Bucket sums (tottime, not cumtime — cumtime double-counts when
    # callers and callees fall in the same bucket).
    by_bucket_tt: dict[str, float] = defaultdict(float)
    by_bucket_calls: dict[str, int] = defaultdict(int)
    for label, cc, _nc, tt, _ct in rows:
        bucket = _bucket_for(label)
        # Use tottime not cumtime for the bucket sum (cumtime double-counts
        # callers/callees in the same bucket).
        by_bucket_tt[bucket] += tt
        by_bucket_calls[bucket] += cc

    total_tt = sum(by_bucket_tt.values())
    ordered = sorted(by_bucket_tt.items(), key=lambda kv: -kv[1])

    out = []
    out.append(f"# Profile: {prof_path.name}\n")
    out.append(f"Total measured tottime: **{total_tt * 1000:.1f} ms**.\n\n")
    out.append("## Cost by module bucket (tottime, not cumtime)\n\n")
    out.append("| Bucket | tottime (ms) | % | calls |\n")
    out.append("|---|---:|---:|---:|\n")
    for bucket, tt in ordered:
        if tt == 0 and by_bucket_calls[bucket] == 0:
            continue
        pct = (tt / total_tt * 100) if total_tt > 0 else 0.0
        out.append(
            f"| {bucket} | {tt * 1000:.1f} | {pct:.1f}% "
            f"| {by_bucket_calls[bucket]:,} |\n"
        )
    out.append("\n## Top 20 cumtime frames\n\n")
    out.append("| cumtime (ms) | tottime (ms) | calls | function |\n")
    out.append("|---:|---:|---:|---|\n")
    rows.sort(key=lambda r: -r[4])  # by cumtime
    for label, cc, _nc, tt, ct in rows[:20]:
        out.append(f"| {ct * 1000:.1f} | {tt * 1000:.1f} | {cc:,} | `{label}` |\n")

    return "".join(out)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    prof_path = Path(argv[1]).resolve()
    if not prof_path.is_file():
        print(f"not a file: {prof_path}", file=sys.stderr)
        return 2
    rendered = _render(prof_path)
    md_path = prof_path.with_suffix(".md")
    md_path.write_text(rendered)
    print(rendered)
    print(f"\n(written to {md_path})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
