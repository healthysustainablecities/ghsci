"""Static contract: CI is the only code gate, so deploy ships only what CI passed.

release.sh runs no tests (ADR 0010, amended 2026-10-05). That is safe only while
three things stay true, and each is one edit away from silently not being: CI
runs everything the old release gate ran, on every push, installed the way the
release is and as cold as a fresh box; the deploy job waits for all of it and is
never cancelled halfway; and deploy.sh refuses any commit other than the one its
run tested.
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


@pytest.mark.parametrize(
    "name", ["python", "contract", "frontend-checks", "frontend-build", "deploy-config"]
)
def test_every_gate_job_runs_on_every_push(name: str) -> None:
    """A job-level `if:` would let a push to main deploy without it."""
    assert "\n    if:" not in _job("ci.yml", name)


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


def test_the_deploy_job_waits_for_every_gate_job_and_ships_its_own_commit() -> None:
    job = _job("ci.yml", "deploy")
    assert (
        "needs: [python, contract, frontend-checks, frontend-build, deploy-config]"
        in job
    )
    assert (
        "if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'"
        in job
    )
    assert "GHSCI_VERIFIED_SHA: ${{ github.sha }}" in job


def test_nothing_ever_cancels_a_deploy_halfway() -> None:
    """switch.sh stops the API before it starts the new one: a deploy cancelled
    in between leaves production down. Only a PR's superseded runs may be
    cancelled in progress. Main runs share one group without cancel-in-progress,
    so a running one always finishes and only a still-pending one is replaced by
    a newer run; deploys also queue on their own never-cancel group."""
    body = (_WORKFLOWS / "ci.yml").read_text()
    assert "group: ci-${{ github.event.pull_request.number || github.ref }}" in body
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in body, (
        "a main run in progress must never be cancelled"
    )
    job = _job("ci.yml", "deploy")
    assert "group: deploy-hpc4ai\n      cancel-in-progress: false" in job


def test_deploy_sh_refuses_anything_ci_did_not_verify_before_building() -> None:
    script = (_ROOT / "deploy" / "deploy.sh").read_text()
    check = script.index('if [ "$COMMIT" != "$VERIFIED" ]; then')
    assert '[ -n "$VERIFIED" ] || {' in script[:check]
    assert check < script.index('"$BUILDER/deploy/release.sh"')


def test_promote_moves_production_only_forward_after_every_gate() -> None:
    """The pull deploy (ADR 0013) ships whatever `production` points at, so the
    one job that moves it must wait for every check, run only for main, and
    fast-forward only: a forced or unguarded push would let a re-run of an old
    run roll production back."""
    job = _job("ci.yml", "promote")
    assert (
        "needs: [python, contract, frontend-checks, frontend-build, deploy-config]"
        in job
    )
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
