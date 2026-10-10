"""Static contract: CI is the only code gate, so production ships only what CI passed.

release.sh runs no tests (ADR 0010, amended 2026-10-05). That is safe only while
two things stay true, and each is one edit away from silently not being: CI runs
everything the old release gate ran, on every push, installed the way the
release is and as cold as a fresh box; and `promote`, which moves the one ref
the box deploys (ADR 0013), waits for all of it and only ever moves forward.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOWS = _ROOT / ".github" / "workflows"


def _job(workflow: str, name: str) -> str:
    body = (_WORKFLOWS / workflow).read_text()
    match = re.search(rf"^  {name}:\n(.*?)(?=^  [\w-]+:\n|\Z)", body, re.M | re.S)
    assert match, f"{workflow} has no job {name!r}"
    return match.group(1)


@pytest.mark.parametrize(
    "name", ["python", "contract", "frontend-checks", "frontend-build"]
)
def test_every_gate_job_runs_on_every_push(name: str) -> None:
    """A job-level `if:` would let a push to main be promoted without it."""
    assert "\n    if:" not in _job("ci.yml", name)


def test_the_report_and_deploy_checks_ride_in_gate_jobs() -> None:
    """Four jobs for four runners: the report PDFs and the deployment surface
    are checked inside the Python jobs, so promote still waits for them."""
    python, contract = _job("ci.yml", "python"), _job("ci.yml", "contract")
    assert "make test-reports" in python
    for check in (
        "bash -n",
        "shellcheck --severity",
        "zizmor --offline",
        "systemd-analyze verify",
    ):
        assert check in contract, check
    assert '"$NGINX_BIN" -t -p' in contract


def test_the_python_jobs_run_the_whole_former_release_gate() -> None:
    """`test-fast` split across two jobs side by side, with nothing dropped."""
    python, contract = _job("ci.yml", "python"), _job("ci.yml", "contract")
    assert "make lint type-check test-decorator test-unit" in python
    assert "make test-contract" in contract
    makefile = (_ROOT / "Makefile").read_text()
    assert "test-fast: test-decorator test-unit test-contract" in makefile
    for job in (python, contract):
        # Without the DSN the Postgres legs SKIP, and the server edition ships untested.
        assert "GHSCI_TEST_POSTGRES_DSN: ${{ vars.GHSCI_CI_POSTGRES_DSN }}" in job


@pytest.mark.parametrize("name", ["python", "contract"])
def test_the_python_jobs_install_the_locks_into_a_cold_environment(name: str) -> None:
    """#480: a warm ~/.duckdb let CI pass a bug the deploy box then caught."""
    assert "uses: ./.github/actions/install-locked" in _job("ci.yml", name)
    action = (
        _ROOT / ".github" / "actions" / "install-locked" / "action.yml"
    ).read_text()
    # Nothing unhashed: an unpinned pip upgrade fetched whatever PyPI served.
    assert "--upgrade pip" not in action
    assert 'python -m venv "$RUNNER_TEMP/venv"' in action
    # uv.lock rendered with the release's server extra, plus the test extra.
    assert '"$V/uv" export --locked' in action
    assert "--extra server --extra test" in action
    assert '--require-hashes -r "$RUNNER_TEMP/requirements-test.lock.txt"' in action
    assert 'echo "HOME=$RUNNER_TEMP/home" >> "$GITHUB_ENV"' in action


@pytest.mark.parametrize(
    "workflow",
    ["ci.yml", "nightly.yml", "network-smoke.yml", "frontend-qualification.yml"],
)
def test_test_workflows_install_only_the_locks(workflow: str) -> None:
    """An unpinned `pip install -e .` tests whatever PyPI resolved that day on
    an interpreter that keeps every earlier job's leftovers — not what ships."""
    body = (_WORKFLOWS / workflow).read_text()
    assert "pip install -e" not in body
    assert "uses: ./.github/actions/install-locked" in body


def test_a_main_run_in_progress_is_never_cancelled() -> None:
    """Only a PR's superseded runs may be cancelled in progress. Main runs share
    one group without cancel-in-progress, so a running one always finishes and
    promotes, and only a still-pending one is replaced by a newer run."""
    body = (_WORKFLOWS / "ci.yml").read_text()
    assert "group: ci-${{ github.event.pull_request.number || github.ref }}" in body
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in body, (
        "a main run in progress must never be cancelled"
    )


def test_no_workflow_runs_on_the_production_host() -> None:
    """ADR 0013: production pulls; nothing on GitHub may reach it. The old
    deploy runner's label must not come back in any workflow."""
    for workflow in _WORKFLOWS.glob("*.yml"):
        assert "[self-hosted, ghsci]" not in workflow.read_text(), workflow.name


def test_promote_moves_production_only_forward_after_every_gate() -> None:
    """The pull deploy (ADR 0013) ships whatever `production` points at, so the
    one job that moves it must wait for every check, run only for main, and
    fast-forward only: a forced or unguarded push would let a re-run of an old
    run roll production back."""
    jobs = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text())["jobs"]
    assert set(jobs["promote"]["needs"]) == set(jobs) - {"promote"}
    job = _job("ci.yml", "promote")
    assert "github.ref == 'refs/heads/main'" in job
    assert "git merge-base --is-ancestor FETCH_HEAD" in job
    assert 'git push origin "$GITHUB_SHA:refs/heads/production"' in job
    assert "--force" not in job and '"+$GITHUB_SHA' not in job
    assert "contents: write" in job


def test_only_promote_can_write_to_the_repository() -> None:
    body = (_WORKFLOWS / "ci.yml").read_text()
    assert body.count("contents: write") == 1
    assert "contents: write" in _job("ci.yml", "promote")


def test_only_ops_status_may_write_issues() -> None:
    """Alerting lives in one place (ops-status.yml); no build or deploy workflow
    needs, or gets, the right to write issues."""
    writers = sorted(
        workflow.name
        for workflow in _WORKFLOWS.glob("*.yml")
        if "issues: write" in workflow.read_text()
    )
    assert writers == ["ops-status.yml"]


def test_indicator_certification_runs_when_its_execution_path_changes() -> None:
    """Path-filtered, not removed: a PR that changes the indicators, the worker,
    storage or this harness must still be certified at city scale before merge."""
    body = (_WORKFLOWS / "indicator-cert.yml").read_text()
    for path in (
        "src/ghsci/indicators/**",
        "src/ghsci/orchestration/**",
        "src/ghsci/storage/**",
        "src/ghsci_server/**",
        "tests/perf/**",
        "uv.lock",
    ):
        assert f'"{path}"' in body, path
    assert "indicator-cert" not in _job("ci.yml", "python")
