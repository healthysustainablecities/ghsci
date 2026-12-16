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


def test_python_runs_on_every_push() -> None:
    """It holds the tests that read svelte/ and the secrets scan, so no change
    can skip it."""
    assert "\n    if:" not in _job("ci.yml", "python")


@pytest.mark.parametrize(
    ("name", "verdict"),
    [
        ("contract", "backend"),
        ("frontend-checks", "frontend"),
        ("frontend-build", "frontend"),
    ],
)
def test_a_gate_job_is_skipped_only_on_an_explicit_verdict(
    name: str, verdict: str
) -> None:
    """A job-level `if:` lets a push be promoted without the job, so it is
    allowed only as the changes job's explicit `false`: the job runs on anything
    else, and promote accepts its absence on nothing else."""
    assert f"\n    if: needs.changes.outputs.{verdict} != 'false'\n" in _job(
        "ci.yml", name
    )
    promote = _job("ci.yml", "promote")
    assert "!cancelled()" in promote
    assert "needs.changes.result == 'success'" in promote
    assert "needs.python.result == 'success'" in promote
    accepted = (
        f"(needs.{name}.result == 'success'"
        f" || needs.changes.outputs.{verdict} == 'false')"
    )
    assert accepted in promote


def test_main_is_compared_with_what_production_runs() -> None:
    """Against the previous commit, a main run that replaced a pending one, or
    followed a red one, would skip jobs for files production never passed with."""
    changes = _job("ci.yml", "changes")
    assert "git fetch --quiet --no-tags --depth=1 origin production" in changes
    assert 'git diff --no-renames --name-only "$base" HEAD' in changes
    assert "base=FETCH_HEAD" in changes
    assert "set -euo pipefail" in changes  # a diff that fails, fails the run
    assert "persist-credentials: false" in changes
    assert "git -c" not in changes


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


def test_the_supply_chain_is_checked_before_promote() -> None:
    """Known vulnerabilities in every lock ride in the contract job, which every
    lock change reaches; secrets in the tree in python, which every change
    reaches. Promote waits for both (plan SEC-3)."""
    contract, python = _job("ci.yml", "contract"), _job("ci.yml", "python")
    assert "run: make audit" in contract
    assert '"$GITLEAKS" dir . --config .gitleaks.toml' in python
    # On the checkout alone, before any test writes into the tree.
    assert python.index("name: gitleaks") < python.index("name: Lint, type-check")
    # The scanner is fetched by its content digest and checked against it.
    assert "sha256sum --check --quiet" in python
    assert "LAYER: sha256:" in python
    frontend = _job("ci.yml", "frontend-checks")
    assert "npm audit --omit=dev --audit-level=high" in frontend
    assert "npm audit signatures" in frontend
    # Exceptions are matched on the secret, never on whole files, so a real key
    # beside a false positive is still caught.
    gitleaks = (_ROOT / ".gitleaks.toml").read_text()
    assert 'regexTarget = "secret"' in gitleaks
    assert "paths" not in gitleaks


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
        # ...so a run without one fails instead (tests/_support/backends.py).
        assert 'GHSCI_REQUIRE_POSTGRES: "1"' in job


def test_tiers_4_and_5_gate_every_push() -> None:
    """Loader integration and the apply smoke ran only nightly, so a change that
    broke them deployed first and went red the next morning. They run in the
    contract job, whose verdict promote waits for, against a Postgres cluster
    of the job's own: they create databases and act as the app role, rights the
    CI role must never hold on production's shared cluster."""
    contract = _job("ci.yml", "contract")
    assert "make test-integration-e2e" in contract
    assert '"$bin/initdb"' in contract
    assert "GHSCI_TEST_POSTGRES_DSN: ${{ steps.pg.outputs.dsn }}" in contract
    assert 'pg_ctl" --pgdata "$RUNNER_TEMP/pg" --mode fast stop' in contract
    # The shared cluster's DSN stays the job's for Tier 3.
    assert "GHSCI_TEST_POSTGRES_DSN: ${{ vars.GHSCI_CI_POSTGRES_DSN }}" in contract
    nightly = _job("nightly.yml", "e2e")
    assert 'GHSCI_REQUIRE_POSTGRES: "1"' in nightly


@pytest.mark.parametrize(
    "target",
    [
        "test-decorator",
        "test-unit",
        "test-contract",
        "test-integration",
        "test-e2e",
        "test-integration-e2e",
        "test-reports",
    ],
)
def test_every_gate_tier_has_a_per_test_timeout(target: str) -> None:
    """A hung test otherwise runs its job into timeout-minutes, which reports
    "cancelled" and names no test. The thread method, because a hang inside
    DuckDB or GEOS never returns to the interpreter for a signal to interrupt."""
    makefile = (_ROOT / "Makefile").read_text()
    recipe = re.search(rf"^{target}:\n((?:\t.*\n)+)", makefile, re.M)
    assert recipe, target
    assert "$(PYTEST_TIMEOUT)" in recipe.group(1), target
    setting = re.search(r"^PYTEST_TIMEOUT \?= (.+)$", makefile, re.M)
    assert setting
    assert "--timeout=" in setting.group(1)
    assert "--timeout-method=thread" in setting.group(1)


def test_no_workflow_runs_docker() -> None:
    """ADR 0010: the runners share the production host, and the docker group is
    root on it. The image is built rootless (container.yml), never by docker or
    a service container."""
    for workflow in _WORKFLOWS.glob("*.yml"):
        body = workflow.read_text()
        assert not re.search(r"^\s*(?:run:\s*)?docker\s", body, re.M), workflow.name
        assert "\n    services:" not in body, workflow.name


def test_the_image_is_built_and_run_rootless_when_the_host_allows_it() -> None:
    """The optional image is not what production runs, so it does not gate
    promote; it is built and smoke-run once the host has rootless podman, a
    one-time root step (docs/DEPLOY.md) the variable records."""
    body = (_WORKFLOWS / "container.yml").read_text()
    job = _job("container.yml", "image")
    assert "if: vars.GHSCI_CI_PODMAN == '1'" in job
    assert "podman build" in job
    assert "/api/v1/health" in job
    assert "podman rmi" in job
    assert "persist-credentials: false" in job
    for path in ("Dockerfile", "uv.lock", "svelte/package-lock.json"):
        assert f'"{path}"' in body, path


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


def test_promotes_token_never_touches_the_disk_or_a_command_line() -> None:
    """The runners keep their workspace between jobs, and share their host: a
    persisted credential lands in .git/config for the next job to read, and one
    on a command line is in /proc for every user of the box (plan SEC-2)."""
    jobs = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text())["jobs"]
    steps = jobs["promote"]["steps"]
    checkout = next(
        s for s in steps if s.get("uses", "").startswith("actions/checkout")
    )
    assert checkout["with"]["persist-credentials"] is False
    holders = [s for s in steps if "github.token" in str(s.get("env", {}))]
    assert len(holders) == 1
    push = holders[0]["run"]
    assert "GIT_CONFIG_KEY_0" in push and "git -c" not in push
    assert "::add-mask::" in push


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
    storage or this harness is still certified at city scale before merge, on the
    embedded edition. Both editions and the scaling contracts run nightly on
    main, where a red run opens an ops alert."""
    body = (_WORKFLOWS / "indicator-cert.yml").read_text()
    workflow = yaml.safe_load(body)
    triggers = workflow[True]  # PyYAML reads the bare `on:` key as a boolean
    paths = triggers["pull_request"]["paths"]
    for path in (
        "src/ghsci/indicators/**",
        "src/ghsci/orchestration/**",
        "src/ghsci/storage/**",
        "src/ghsci_server/**",
        "tests/perf/**",
    ):
        assert path in paths, path
    # A dependency bump alone is certified overnight, not on its PR.
    assert not {"uv.lock", "pyproject.toml", "*.lock.txt"} & set(paths)
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    job = _job("indicator-cert.yml", "indicator-cert")
    assert (
        "github.event_name == 'pull_request' && '[\"duckdb\"]'"
        ' || \'["duckdb", "postgres"]\''
    ) in job
    assert "if: github.event_name != 'pull_request'\n" in job  # scaling: nightly
    # Only the postgres cell queues on the shared schema's lock.
    assert job.count('if [ "$GHSCI_BENCH_BACKEND" = postgres ]; then') == 2
    assert "indicator-cert" not in _job("ci.yml", "python")
    ops = (_WORKFLOWS / "ops-status.yml").read_text()
    assert "Indicator certification]" in ops and '"indicator-cert.yml"]' in ops
