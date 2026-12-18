"""scripts/ci_changes.py: which of ci.yml's gated jobs a change can reach.

A job it wrongly calls unreachable is skipped on main and promoted without, so
these pin the cases that skip something, and the one way the frontend list can
drift: the web app reading a new file outside svelte/.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts.ci_changes import _FRONTEND, classify, reuse

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]


def _verdict(*paths: str) -> dict[str, bool]:
    return classify(list(paths), _ROOT)


def test_a_web_app_change_skips_the_backend_and_the_pipeline() -> None:
    assert _verdict("svelte/src/lib/map/Map.svelte", "CHANGELOG.md") == {
        "backend": False,
        "frontend": True,
        "pipeline": False,
    }


def test_an_api_change_skips_the_frontend_and_the_pipeline() -> None:
    assert _verdict("src/ghsci/api/routes/projects.py", "tests/unit/api/x.py") == {
        "backend": True,
        "frontend": False,
        "pipeline": False,
    }


@pytest.mark.parametrize(
    "path",
    [
        "src/ghsci/indicators/builtins/accessibility.py",
        "src/ghsci/loaders/builtins/gtfs.py",
        "src/ghsci/caching.py",
        "src/ghsci_server/storage/x.py",
        "tests/_support/real_chain.py",
        "uv.lock",
        "build-requirements.lock.txt",
        "tests/e2e/test_reference_project_layout_parity.py",  # carries the mark
    ],
)
def test_the_computation_runs_the_pipeline_tests(path: str) -> None:
    verdict = _verdict(path)
    assert verdict["backend"] and verdict["pipeline"]


def test_prose_alone_runs_neither_gated_job() -> None:
    assert _verdict("docs/DEPLOY.md", "README.md") == dict.fromkeys(
        ("backend", "frontend", "pipeline"), False
    )


def test_a_path_it_cannot_place_runs_the_backend() -> None:
    assert _verdict("some/new/top-level/thing.toml")["backend"]


def test_files_both_sides_read_run_both() -> None:
    for path in ("openapi.json", "src/ghsci/i18n/languages.json", "tests/fixtures/x"):
        verdict = _verdict(path)
        assert verdict["backend"] and verdict["frontend"], path


@pytest.mark.parametrize("path", [".github/workflows/ci.yml", "scripts/ci_changes.py"])
def test_a_change_to_the_gate_runs_everything(path: str) -> None:
    assert all(_verdict("svelte/x.ts", path).values())


def test_every_file_the_web_app_reads_outside_svelte_is_frontend() -> None:
    """A '../' read that leaves svelte/ (vite.config.ts's language list, the
    fixtures the unit tests import) is a file whose change must run the
    frontend jobs."""
    svelte = _ROOT / "svelte"
    outside = set()
    for file in svelte.rglob("*"):
        rel = file.relative_to(svelte).parts
        if rel[0] in {"node_modules", ".svelte-kit", "build"} or not file.is_file():
            continue
        if file.suffix not in {".ts", ".js", ".mjs", ".cjs", ".svelte"}:
            continue
        for ref in re.findall(r"""['"`]((?:\.\./)+[^'"`\s]+)""", file.read_text()):
            target = (file.parent / ref).resolve()
            if not target.is_relative_to(svelte):
                outside.add(target.relative_to(_ROOT).as_posix())
    assert outside, "the scan must see the reads it exists for"
    assert not {p for p in outside if not p.startswith(_FRONTEND)}


_ALL = {"python": True, "backend": True, "frontend": True, "pipeline": True}
_PASSED = dict.fromkeys(
    ("python", "contract", "frontend-checks", "frontend-build"), "success"
)


def test_a_pr_pass_on_the_same_tree_skips_every_job_on_main() -> None:
    verdict = {"tree": "t", "pipeline": True, "results": _PASSED}
    assert reuse(_ALL, verdict, "t") == {
        **_ALL,
        **dict.fromkeys(("python", "backend", "frontend"), False),
    }


def test_another_tree_reuses_nothing() -> None:
    verdict = {"tree": "other", "pipeline": True, "results": _PASSED}
    assert reuse(_ALL, verdict, "t") == _ALL


def test_a_job_that_did_not_pass_runs_and_both_frontend_jobs_must_pass() -> None:
    results = {**_PASSED, "contract": "failure", "frontend-build": "skipped"}
    verdict = {"tree": "t", "pipeline": True, "results": results}
    assert reuse(_ALL, verdict, "t") == {**_ALL, "python": False}


def test_a_pr_run_without_the_pipeline_tests_covers_only_the_frontend() -> None:
    """Main's diff against production can reach the computation when the PR's
    diff against its base did not; the same tree then needs the pipeline tests."""
    verdict = {"tree": "t", "pipeline": False, "results": _PASSED}
    assert reuse(_ALL, verdict, "t") == {**_ALL, "frontend": False}
    no_pipeline = {**_ALL, "pipeline": False}
    assert reuse(no_pipeline, verdict, "t") == dict.fromkeys(_ALL, False)
