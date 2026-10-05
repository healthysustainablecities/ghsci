"""Static contract: CI is the only code gate, so deploy ships only what CI passed.

release.sh runs no tests (ADR 0010, amended 2026-10-05). That is safe only while
two things stay true, and each is one edit away from silently not being: CI runs
everything the old release gate ran, on every push, installed the way the release
is and as cold as a fresh box; and deploy.sh refuses any commit other than the
one CI verified.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOWS = _ROOT / ".github" / "workflows"


def _job(workflow: str, name: str) -> str:
    body = (_WORKFLOWS / workflow).read_text()
    match = re.search(rf"^  {name}:\n(.*?)(?=^  [\w-]+:\n|\Z)", body, re.M | re.S)
    assert match, f"{workflow} has no job {name!r}"
    return match.group(1)


@pytest.mark.parametrize("name", ["python", "frontend", "deploy-config"])
def test_every_gate_job_runs_on_every_push(name: str) -> None:
    """A job-level `if:` would let a push to main go green without it, and
    deploy.yml waits for nothing but this workflow's verdict."""
    assert "\n    if:" not in _job("ci.yml", name)


def test_the_python_job_runs_the_whole_former_release_gate() -> None:
    job = _job("ci.yml", "python")
    assert "make lint type-check test-fast" in job
    # Without the DSN the Postgres legs SKIP, and the server edition ships untested.
    assert "GHSCI_TEST_POSTGRES_DSN: ${{ vars.GHSCI_CI_POSTGRES_DSN }}" in job


def test_the_python_job_installs_the_locks_into_a_cold_environment() -> None:
    """#480: a warm ~/.duckdb let CI pass a bug the deploy box then caught."""
    job = _job("ci.yml", "python")
    assert 'python -m venv "$RUNNER_TEMP/venv"' in job
    assert "--require-hashes -r requirements-test.lock.txt" in job
    assert 'echo "HOME=$RUNNER_TEMP/home" >> "$GITHUB_ENV"' in job


def test_deploy_yml_hands_over_the_commit_ci_verified() -> None:
    body = (_WORKFLOWS / "deploy.yml").read_text()
    assert "github.event.workflow_run.event == 'push'" in body
    assert "github.event.workflow_run.head_sha" in body
    assert "GHSCI_VERIFIED_SHA: ${{ steps.verified.outputs.sha }}" in body


def test_deploy_sh_refuses_anything_ci_did_not_verify_before_building() -> None:
    script = (_ROOT / "deploy" / "deploy.sh").read_text()
    check = script.index('if [ "$COMMIT" != "$VERIFIED" ]; then')
    assert '[ -n "$VERIFIED" ] || {' in script[:check]
    assert check < script.index('"$BUILDER/deploy/release.sh"')
