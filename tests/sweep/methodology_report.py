"""Render the v0 → v1 methodology comparison from two sweep arms.

    python -m tests.sweep.methodology_report V0.jsonl V1.jsonl [--out REPORT.md]

Both arms must come from ONE ``GHSCI_SWEEP_DIR`` and differ only in
``--methodology`` (see ``tests.sweep.driver``); otherwise the projects differ,
the feature ids differ, and every slug reports a change for reasons that have
nothing to do with science — the failure mode ``tests.sweep.baseline_diff``
warns about.

What the arms can and cannot answer:

- **Region grain is a city score.** One value per region means ``min == max ==
  the published figure``, so the per-city delta is exact and needs no extra
  plumbing.
- **Grid grain is a summary.** The artifact keeps count/extremes/digest per
  slug, not the
  per-cell vector, so a cell-level distribution is not reconstructable
  here. The digest still answers the question that matters for a flip — did
  this surface change at all — and the extremes bound how far.

Attribution is a static table below, keyed by slug family. It is a judgement
about which methodology change moves which indicator, written down once where
it can be argued with, rather than re-derived by whoever reads the numbers.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ghsci.indicators.metrics import PORTAL_GRAINS

#: Slug substring -> the methodology changes that can move it, most direct
#: first. Every v1 switch that alters a distance moves every distance-derived
#: score, so the connector/unit-scaling and network-shape entries are listed on
#: everything they touch rather than only where they are most visible.
_ATTRIBUTION: tuple[tuple[str, str], ...] = (
    (
        "pt_gtfs",
        "PR8 GTFS service-coverage gate (a stop serving <80% of requested "
        "dates no longer counts) + PR6/PR7 distance changes",
    ),
    (
        "public_open_space",
        "PR9 entrance-first destinations (network crossings define entrances; "
        "frontage sampled at 20 m) + PR6/PR7 distance changes",
    ),
    (
        "pct_access",
        "PR10 all-origins grid support (every on-network sample point scores, "
        "aggregated to its covering cell) + PR6/PR7 distance changes",
    ),
    (
        "nh_intersection_density",
        "PR7 component retention + edge-intersection truncation + junction "
        "dedup — all three change which nodes and edges exist",
    ),
    (
        "nh_pop_density",
        "PR7 component retention + edge-intersection truncation (network "
        "shape) reaching a different set of cells",
    ),
    (
        "sample_point_count",
        "PR7 junction dedup (coincident sample points at a junction collapse "
        "to one) — this is a change to the SUPPORT, not to anyone's access",
    ),
    (
        "walkability",
        "composite of the two densities and daily living, so it inherits "
        "PR6-PR10; a z-sum also amplifies component shifts",
    ),
    (
        "daily_living",
        "sum of three access components, so it inherits PR6/PR8/PR9",
    ),
    (
        "distance",
        "PR6 symmetric connectors + snap cap + offset unit scaling, and PR7 "
        "network-shape changes",
    ),
    (
        "access",
        "PR6 symmetric connectors + snap cap + offset unit scaling, and PR7 "
        "network-shape changes",
    ),
)

_UNATTRIBUTED = "**UNATTRIBUTED — needs a hand check**"
"""What an indicator gets when the table has no entry for it.

Deliberately not a catch-all guess. This table used to end with an entry
matching every slug, which meant an indicator nobody had thought about was
confidently blamed on the connector and network-shape changes — and
``region_area_sqkm`` moving has nothing to do with connectors. A wrong cause
stated plainly is worse than an admission, because the reader stops looking.
"""


def _attribution(slug: str) -> str:
    for needle, cause in _ATTRIBUTION:
        if needle in slug:
            return cause
    return _UNATTRIBUTED


def _load(path: Path) -> dict[str, dict[str, Any]]:
    """``{case_key: record}``, and refuse a file that is not one arm."""
    cases: dict[str, dict[str, Any]] = {}
    for line in path.read_text().splitlines():
        if line.strip():
            record = json.loads(line)
            cases[record["case_key"]] = record
    return cases


def _indicators(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {ind["slug"]: ind for ind in record.get("indicators", [])}


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def has_meaningful_zero(slug: str) -> bool:
    """Whether a percentage change means anything for this indicator.

    A percentage needs a ratio scale — a real, fixed zero, so that "20 % more"
    is a statement about the quantity rather than about where the origin
    happens to sit. Indicators declaring ``valid_min=None`` are the index
    scores: ``pop_walkability`` is a sum of z-scores, centred near zero by
    construction and freely negative.

    Reporting a percentage on those is not a rounding concern, it is a wrong
    number. Valletta's walkability went from -0.063 to -0.038 — an absolute
    move of 0.026 z-units, about a sixtieth of the index's spread — and came
    out as **+40 %**, topping a "largest movers" table above changes twenty
    times its size. The ranking was measuring proximity to zero.

    Unknown slugs fall back to True, matching the old behaviour rather than
    silently suppressing a number.
    """
    from ghsci.indicators.registry import (
        IndicatorRegistryError,
        indicator_registry,
    )

    try:
        spec = indicator_registry.get(slug).__indicator_spec__
    except (IndicatorRegistryError, AttributeError):
        # An unrecognised slug ONLY: fall back to a percentage, matching the
        # old behaviour rather than silently suppressing a number. Anything
        # else — an import failure, an unreadable registry — propagates, because
        # a registry that cannot be read would otherwise answer True for every
        # slug and silently reinstate percentages on the index scores this
        # function exists to protect.
        return True
    return getattr(spec, "valid_min", 0.0) is not None


def _change(slug: str, before: float | None, after: float | None) -> str:
    if before is None or after is None:
        return "—"
    if not has_meaningful_zero(slug):
        return f"{after - before:+.3f}"
    if before == 0:
        return "n/a" if after == 0 else "from zero"
    return f"{(after - before) / abs(before) * 100:+.2f}%"


def _delta_row(slug: str, before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    b, a = before.get("min_value"), after.get("min_value")
    return [slug, _fmt(b), _fmt(a), _change(slug, b, a), _attribution(slug)]


def _table(header: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "_none_\n"
    widths = [
        max(len(str(cell)) for cell in [header[i], *[r[i] for r in rows]])
        for i in range(len(header))
    ]

    def line(cells: list[str]) -> str:
        return (
            "| "
            + " | ".join(str(c).ljust(widths[i]) for i, c in enumerate(cells))
            + " |"
        )

    out = [line(header), "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    out.extend(line(r) for r in rows)
    return "\n".join(out) + "\n"


def _arm_label(cases: dict[str, dict[str, Any]], path: Path) -> str:
    """What an arm actually IS, read from its records rather than assumed.

    The two arms of this comparison need not be v0 and v1: the same generator
    serves the resolution question, where BOTH arms are v1 and only the cell
    size differs. Labelling by position printed "legacy_v0 vs v1" over a
    comparison that was nothing of the sort — a caption that quietly
    misattributes the whole table.
    """
    methodologies = {c.get("methodology") for c in cases.values()}
    grids = {c.get("grid_size_m") for c in cases.values()}
    parts = [m for m in sorted(methodologies, key=str) if m] or ["config default"]
    parts += [f"{g} m cells" for g in sorted(grids, key=str) if g]
    return f"`{path.name}` ({', '.join(parts)})"


def render(v0_path: Path, v1_path: Path) -> str:
    v0, v1 = _load(v0_path), _load(v1_path)
    shared = sorted(set(v0) & set(v1))
    out: list[str] = ["# Methodology comparison\n"]
    out.append(
        f"Arms: {_arm_label(v0, v0_path)} vs {_arm_label(v1, v1_path)}, "
        f"{len(shared)} case(s) in both.\n"
    )
    missing = sorted((set(v0) | set(v1)) - set(shared))
    if missing:
        out.append(f"\n> Not in both arms, excluded: {', '.join(missing)}\n")

    unchanged_total = 0
    changed_total = 0
    movers: list[tuple[float, bool, str, str, float, float]] = []
    for case in shared:
        before, after = _indicators(v0[case]), _indicators(v1[case])
        out.append(f"\n## {case}\n")

        region_rows: list[list[str]] = []
        grid_changed: list[list[str]] = []
        unchanged: list[str] = []
        for slug in sorted(set(before) & set(after)):
            b, a = before[slug], after[slug]
            if b.get("result_grain") not in PORTAL_GRAINS:
                continue
            same = b.get("values_sha256") is not None and b.get(
                "values_sha256"
            ) == a.get("values_sha256")
            if same:
                unchanged.append(slug)
                unchanged_total += 1
                continue
            changed_total += 1
            if b.get("result_grain") == "region":
                region_rows.append(_delta_row(slug, b, a))
                before_v, after_v = b.get("min_value"), a.get("min_value")
                if before_v is not None and after_v is not None:
                    # Rank each indicator on its own scale. Mixing a ratio-scale
                    # percentage with an index's absolute shift into one ordering
                    # ranks by proximity to zero, not by size of change.
                    ratio = has_meaningful_zero(slug)
                    if ratio and before_v == 0:
                        pass
                    else:
                        magnitude = (
                            abs((after_v - before_v) / abs(before_v)) * 100
                            if ratio
                            else abs(after_v - before_v)
                        )
                        movers.append((magnitude, ratio, case, slug, before_v, after_v))
            else:
                grid_changed.append(
                    [
                        slug,
                        f"{_fmt(b.get('min_value'))} … {_fmt(b.get('max_value'))}",
                        f"{_fmt(a.get('min_value'))} … {_fmt(a.get('max_value'))}",
                        f"{b.get('count')} → {a.get('count')}",
                        _attribution(slug),
                    ]
                )

        out.append("\n### Region grain — the published city figures\n\n")
        out.append(
            _table(["indicator", "v0", "v1", "change", "attributed to"], region_rows)
        )
        out.append("\n### Grid grain — range and cell count\n\n")
        out.append(
            _table(
                ["indicator", "v0 range", "v1 range", "cells", "attributed to"],
                grid_changed,
            )
        )
        if unchanged:
            out.append(
                f"\nBit-identical under both methodologies ({len(unchanged)}): "
                + ", ".join(f"`{s}`" for s in unchanged)
                + "\n"
            )

    summary = [
        f"\n**{changed_total} published (case, indicator) pairs moved; "
        f"{unchanged_total} are bit-identical.**\n",
        "\n## Largest movers\n\n",
        "The city figures that move most, biggest first. A flip is a decision "
        "about these numbers, so they lead rather than sit inside a per-city "
        "table — anything here is a published figure changing under readers "
        "who did not ask for a new methodology.\n\n",
        "\nSplit by scale, because they cannot share a ranking. A percentage "
        "needs a real zero; the index scores are sums of z-scores, centred near "
        "zero and freely negative, so a percentage on one measures proximity to "
        "the origin rather than size of change.\n",
        "\n### Ratio-scale indicators — percentage change\n\n",
        _table(
            ["city", "indicator", "v0", "v1", "change", "attributed to"],
            [
                [case, slug, _fmt(b), _fmt(a), _change(slug, b, a), _attribution(slug)]
                for _m, ratio, case, slug, b, a in sorted(movers, reverse=True)
                if ratio
            ][:12],
        ),
        "\n### Index scores — absolute change, in index units\n\n",
        _table(
            ["city", "indicator", "v0", "v1", "change", "attributed to"],
            [
                [case, slug, _fmt(b), _fmt(a), _change(slug, b, a), _attribution(slug)]
                for _m, ratio, case, slug, b, a in sorted(movers, reverse=True)
                if not ratio
            ][:12],
        ),
    ]
    out[2:2] = summary
    return "".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("v0", type=Path)
    parser.add_argument("v1", type=Path)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    report = render(args.v0, args.v1)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report)
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
