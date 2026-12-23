"""Which of ci.yml's gated jobs a change can reach, from the paths it touches.

Reads the changed paths, one per line, on stdin and prints ``backend=``,
``frontend=`` and ``pipeline=`` lines (``true``/``false``) for $GITHUB_OUTPUT.
ci.yml skips a job only on an explicit ``false``, so whatever this cannot place
runs:

- backend   the contract job (Tier 3-5, deploy config): any path but the web
            app and prose.
- frontend  the two frontend jobs: svelte/, the API contract its types are
            generated from, and the files outside svelte/ it reads (the build's
            language list, the fixtures its unit tests import, the built-in
            POI category list the map's colours are pinned to).
- pipeline  the tests marked ``pipeline`` (pyproject.toml): the package's
            computation, not its delivery layer, the server edition, the shared
            test support, what installs it, and any test file carrying the mark.

A change to the gate itself (ci.yml, this file) runs everything. Standard
library only: the job that runs this has no venv.

On main, ``--verdict`` names what a pull request's run recorded for the same
tree (ci.yml's ``verdict`` job), and a job that run passed is reported
``false``: the same files were already checked, so main need not check them
again. ``python`` is always ``true`` otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_GATE = (".github/workflows/ci.yml", "scripts/ci_changes.py")

_NOT_BACKEND = ("svelte/", "docs/")

_FRONTEND = (
    "svelte/",
    "openapi.json",
    "src/ghsci/colours.json",
    "src/ghsci/i18n/",
    "src/ghsci/loaders/data/who_destinations.yaml",
    "tests/fixtures/",
)

_PIPELINE = (
    "src/ghsci/",
    "src/ghsci_server/",
    "tests/_support/",
    "tests/fixtures/",
    "tests/conftest.py",
    "pyproject.toml",
    "uv.lock",
    "Makefile",
    ".github/actions/",
)
_DELIVERY = (
    "src/ghsci/api/",
    "src/ghsci/auth/",
    "src/ghsci/reports/",
    "src/ghsci/templates/",
    "src/ghsci/i18n/",
    "src/ghsci/colours",
)
_MARK = "mark.pipeline"


def _is_prose(path: str) -> bool:
    return "/" not in path and path.endswith(".md")


def _carries_the_mark(path: str, root: Path) -> bool:
    file = root / path
    return (
        path.startswith("tests/")
        and file.is_file()
        and _MARK in file.read_text(errors="ignore")
    )


def classify(paths: list[str], root: Path = Path()) -> dict[str, bool]:
    if any(p in _GATE for p in paths):
        return dict.fromkeys(("backend", "frontend", "pipeline"), True)
    return {
        "backend": any(not (p.startswith(_NOT_BACKEND) or _is_prose(p)) for p in paths),
        "frontend": any(p.startswith(_FRONTEND) for p in paths),
        "pipeline": any(
            (p.startswith(_PIPELINE) and not p.startswith(_DELIVERY))
            or (p.endswith(".lock.txt") and "/" not in p)
            or _carries_the_mark(p, root)
            for p in paths
        ),
    }


# Each output and the ci.yml jobs it gates; a reused output needs them all passed.
_JOBS = {
    "python": ("python",),
    "backend": ("contract",),
    "frontend": ("frontend-checks", "frontend-build"),
}
# The outputs whose jobs leave the `pipeline` tests out unless asked for them.
_RUN_PIPELINE = ("python", "backend")


def reuse(
    needed: dict[str, bool], verdict: dict[str, Any], tree: str
) -> dict[str, bool]:
    """``needed`` with every job ``verdict`` passed on ``tree`` turned off.

    Same tree, same files: a pass there is a pass here. But a run that left the
    `pipeline` tests out covers a job only when this run would leave them out
    too, because which tests run depends on the diff, not on the tree.
    """
    if verdict.get("tree") != tree:
        return needed
    results = verdict.get("results", {})
    out = dict(needed)
    for output, jobs in _JOBS.items():
        covered = (
            output not in _RUN_PIPELINE
            or not needed["pipeline"]
            or verdict.get("pipeline") is True
        )
        if (
            needed[output]
            and covered
            and all(results.get(j) == "success" for j in jobs)
        ):
            out[output] = False
            print(f"{output}: passed on run {verdict.get('run')}", file=sys.stderr)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verdict", type=Path)
    parser.add_argument("--tree")
    args = parser.parse_args()
    paths = [line for line in sys.stdin.read().splitlines() if line]
    needed = {"python": True, **classify(paths)}
    if args.verdict and args.tree:
        needed = reuse(needed, json.loads(args.verdict.read_text()), args.tree)
    for job, run in needed.items():
        print(f"{job}={str(run).lower()}")


if __name__ == "__main__":
    main()
