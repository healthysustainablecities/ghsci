"""Sum a CI run's per-file test seconds into the shard weights.

Each sharded CI job uploads the lines tests/conftest.py appends under
GHSCI_SHARD_TIMES (one JSON object per pytest session: file -> seconds). This
adds them up across every job of the run and writes tests/shard_weights.json,
which GHSCI_TEST_SHARD reads to split the files by time rather than by count.

    python scripts/shard_weights.py <downloaded artifacts dir> <weights.json>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def total_seconds(lines: list[str]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for line in lines:
        for path, seconds in json.loads(line).items():
            totals[path] = totals.get(path, 0.0) + seconds
    return {path: round(totals[path], 1) for path in sorted(totals)}


def main(argv: list[str]) -> int:
    source, target = Path(argv[1]), Path(argv[2])
    lines = [
        line
        for f in sorted(source.rglob("*.jsonl"))
        for line in f.read_text().splitlines()
        if line.strip()
    ]
    if not lines:
        print(f"no shard times under {source}", file=sys.stderr)
        return 1
    target.write_text(json.dumps(total_seconds(lines), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
