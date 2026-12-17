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
"""

from __future__ import annotations

import sys
from pathlib import Path

_GATE = (".github/workflows/ci.yml", "scripts/ci_changes.py")

_NOT_BACKEND = ("svelte/", "docs/")

_FRONTEND = (
    "svelte/",
    "openapi.json",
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
    ".github/actions/install-locked/",
)
_DELIVERY = (
    "src/ghsci/api/",
    "src/ghsci/auth/",
    "src/ghsci/reports/",
    "src/ghsci/templates/",
    "src/ghsci/i18n/",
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


def main() -> None:
    paths = [line for line in sys.stdin.read().splitlines() if line]
    for job, needed in classify(paths).items():
        print(f"{job}={str(needed).lower()}")


if __name__ == "__main__":
    main()
