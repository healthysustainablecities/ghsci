"""Compare a sweep run against the frozen methodology baseline.

The invariants module deliberately carries no baselines (its checks are
self-properties). Methodology freezing needs one anyway — "did legacy_v0
output change AT ALL?" has no self-property formulation — so it lives here,
as a standalone comparison of two sweep artifacts, outside pytest:

    python -m tests.sweep.baseline_diff CANDIDATE.jsonl [BASELINE.jsonl]

With no BASELINE argument, the committed pointer (``v0_baseline.json`` next
to this file) names the archived artifact; a machine that lacks the archive
gets a loud warning and exit 0 (skip, not pass — say so in the PR).

Per (case, indicator slug): ``values_sha256`` equality is the verdict when
both sides carry it (bit-identity); otherwise count/non_null/min/max is the
degraded fallback (pre-digest baselines). Cases/slugs present on one side
only are reported. Exit 1 on any difference.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

_POINTER = Path(__file__).with_name("v0_baseline.json")


def _load(path: Path) -> dict[tuple[str, str], dict]:
    records: dict[tuple[str, str], dict] = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        case = json.loads(line)
        for ind in case.get("indicators", []):
            records[(case["case_key"], ind["slug"])] = ind
    return records


def _resolve_baseline() -> Path | None:
    if not _POINTER.exists():
        print(f"WARNING: no baseline pointer at {_POINTER}; nothing to compare")
        return None
    pointer = json.loads(_POINTER.read_text())
    path = Path(pointer["path"])
    if not path.is_absolute():
        path = _POINTER.parents[2] / path
    if not path.exists():
        print(
            f"WARNING: baseline artifact {path} is absent on this machine "
            f"(recorded at commit {pointer.get('commit', '?')}); SKIPPING "
            "baseline comparison — this is not a pass."
        )
        return None
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != pointer.get("sha256"):
        print(
            f"ERROR: baseline artifact {path} does not match the committed "
            f"pointer digest — refusing to compare against a mutated baseline."
        )
        raise SystemExit(2)
    return path


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(__doc__)
        return 2
    candidate = _load(Path(args[0]))
    baseline_path = Path(args[1]) if len(args) > 1 else _resolve_baseline()
    if baseline_path is None:
        return 0
    baseline = _load(baseline_path)

    # A candidate is usually a SUBSET sweep (the per-PR two-case parity run);
    # cases it never ran are not differences. Slug-level one-sidedness within
    # a case the candidate DID run still is.
    candidate_cases = {case for case, _slug in candidate}
    baseline = {k: v for k, v in baseline.items() if k[0] in candidate_cases}
    skipped_cases = sorted({case for case, _ in _load(baseline_path)} - candidate_cases)
    if skipped_cases:
        print(
            f"note: {len(skipped_cases)} baseline case(s) not in candidate, not compared: {', '.join(skipped_cases)}"
        )

    differences: list[str] = []
    for key in sorted(set(baseline) | set(candidate)):
        b, c = baseline.get(key), candidate.get(key)
        case, slug = key
        if b is None or c is None:
            differences.append(
                f"{case}/{slug}: only in {'candidate' if b is None else 'baseline'}"
            )
            continue
        b_sha, c_sha = b.get("values_sha256"), c.get("values_sha256")
        if b_sha and c_sha:
            if b_sha != c_sha:
                differences.append(
                    f"{case}/{slug}: values differ (sha {b_sha[:12]} -> {c_sha[:12]}; "
                    f"min {b.get('min_value')} -> {c.get('min_value')}, "
                    f"max {b.get('max_value')} -> {c.get('max_value')})"
                )
            continue
        for field in ("count", "non_null", "min_value", "max_value"):
            if b.get(field) != c.get(field):
                differences.append(
                    f"{case}/{slug}: {field} {b.get(field)} -> {c.get(field)} "
                    "(no digest on one side — degraded comparison)"
                )
                break

    if differences:
        print(f"{len(differences)} difference(s) vs baseline:")
        for line in differences:
            print(f"  {line}")
        return 1
    print(
        f"baseline match: {len(set(baseline) & set(candidate))} (case, slug) "
        "pairs identical"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
