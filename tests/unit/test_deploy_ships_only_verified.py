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
from typing import Any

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
    ("name", "verdict"),
    [
        ("python", "python"),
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


def _parsed_job(workflow: str, name: str) -> dict[str, Any]:
    job: dict[str, Any] = yaml.safe_load((_WORKFLOWS / workflow).read_text())["jobs"][
        name
    ]
    return job


def _step(job: dict[str, Any], command: str) -> dict[str, Any]:
    """The one step whose `run:` starts with ``command``."""
    found = [s for s in job["steps"] if s.get("run", "").startswith(command)]
    assert len(found) == 1, f"{len(found)} steps run {command!r}"
    return found[0]


def test_the_python_jobs_run_the_whole_former_release_gate() -> None:
    """`test-fast` split across two jobs side by side, with nothing dropped."""
    python, contract = (
        _parsed_job("ci.yml", "python"),
        _parsed_job("ci.yml", "contract"),
    )
    _step(python, "make lint type-check test-validation")
    tier_1_2 = _step(python, "make test-decorator test-unit")
    _step(contract, "make test-contract")
    makefile = (_ROOT / "Makefile").read_text()
    assert "test-fast: test-decorator test-unit test-contract" in makefile
    # Every part that runs tests gets a cluster, and a run without one fails
    # instead of skipping the Postgres legs (tests/_support/backends.py): the
    # server edition would otherwise ship untested.
    legs = python["strategy"]["matrix"]["include"]
    assert sorted(leg["shard"] for leg in legs if leg["shard"]) == ["1/2", "2/2"]
    assert "matrix.shard" in tier_1_2["if"]
    cluster = [
        s for s in python["steps"] if s.get("uses") == "./.github/actions/postgres"
    ]
    assert [s.get("if") for s in cluster] == ["matrix.shard"]
    assert python["env"]["GHSCI_REQUIRE_POSTGRES"] == "${{ matrix.shard && '1' || '' }}"
    assert any(s.get("uses") == "./.github/actions/postgres" for s in contract["steps"])
    assert contract["env"]["GHSCI_REQUIRE_POSTGRES"] == "1"


def test_tiers_4_and_5_gate_every_push() -> None:
    """Loader integration and the apply smoke ran only nightly, so a change that
    broke them deployed first and went red the next morning. They run in the
    contract job, whose verdict promote waits for, against a Postgres cluster
    of the job's own, with the restricted runtime roles they act as."""
    contract = _job("ci.yml", "contract")
    assert "make test-integration-e2e" in contract
    nightly = _job("nightly.yml", "e2e")
    assert 'GHSCI_REQUIRE_POSTGRES: "1"' in nightly
    # Without the role logins those tests skip, so each is required as well.
    for job in (contract, nightly):
        assert "uses: ./.github/actions/postgres" in job
        for role in ("app", "maintenance"):
            key = f"GHSCI_TEST_POSTGRES_{role.upper()}_DSN"
            assert f"{key}: ${{{{ steps.pg.outputs.{role}_dsn }}}}" in job
            assert f'GHSCI_REQUIRE_POSTGRES_{role.upper()}_DSN: "1"' in job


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


def test_the_image_is_built_and_smoke_run() -> None:
    """The optional image is not what production runs, so it does not gate
    promote; it is still built and smoke-run on every change to its inputs."""
    body = (_WORKFLOWS / "container.yml").read_text()
    job = _job("container.yml", "image")
    assert "\n    if:" not in job
    assert "podman build" in job
    assert "/api/v1/health" in job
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


def test_the_dependency_cache_never_installs_a_stale_project() -> None:
    """uv keys a cached local build on pyproject.toml alone: a cached project
    build would test an earlier commit's src/. Only main may write the cache,
    so no branch can seed what another branch installs."""
    body = (_WORKFLOWS.parent / "actions" / "install-locked" / "action.yml").read_text()
    assert "--no-cache --no-deps --no-build-isolation ." in body
    assert "if: github.ref == 'refs/heads/main' &&" in body
    assert "actions/cache@" not in body  # restore/save split, never the combined one


def test_a_main_run_in_progress_is_never_cancelled() -> None:
    """Only a PR's superseded runs may be cancelled in progress. Main runs share
    one group without cancel-in-progress, so a running one always finishes and
    promotes, and only a still-pending one is replaced by a newer run."""
    body = (_WORKFLOWS / "ci.yml").read_text()
    assert "group: ci-${{ github.event.pull_request.number || github.ref }}" in body
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in body, (
        "a main run in progress must never be cancelled"
    )


def test_every_job_runs_on_a_github_hosted_runner() -> None:
    """ADR 0029: in a public repository a fork's pull request runs on whatever
    machine the runner lives on, so no job may name a self-hosted runner, or a
    variable that could point at one. ADR 0013: nothing on GitHub reaches the
    production box."""
    for workflow in _WORKFLOWS.glob("*.yml"):
        jobs = yaml.safe_load(workflow.read_text())["jobs"]
        for name, job in jobs.items():
            assert job["runs-on"] == "ubuntu-latest", f"{workflow.name}: {name}"


def test_promote_moves_production_only_forward_after_every_gate() -> None:
    """The pull deploy (ADR 0013) ships whatever `production` points at, so the
    one job that moves it must wait for every check, run only for main, and
    fast-forward only: a forced or unguarded push would let a re-run of an old
    run roll production back."""
    jobs = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text())["jobs"]
    # `verdict` runs on pull requests only, to record their passes for main.
    assert set(jobs["promote"]["needs"]) == set(jobs) - {"promote", "verdict"}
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
    # Only the postgres cell starts a cluster.
    assert (
        "if: matrix.backend == 'postgres'\n        uses: ./.github/actions/postgres"
        in job
    )
    assert "indicator-cert" not in _job("ci.yml", "python")
    ops = (_WORKFLOWS / "ops-status.yml").read_text()
    assert "Indicator certification]" in ops and '"indicator-cert.yml"]' in ops


def test_the_required_check_goes_red_when_a_run_is_cancelled() -> None:
    """A skipped required check counts as passed, so `verdict` must not skip.

    Under ``!cancelled()`` a cancelled run skipped it and the pull request
    could merge without its tests; without `changes` every job is skipped too.
    """
    job = _parsed_job("ci.yml", "verdict")
    assert job["if"].startswith("${{ always() &&")
    gate = next(
        s for s in job["steps"] if s.get("name") == "Every job passed or was not needed"
    )
    assert "if" not in gate
    assert '[ "$CHANGES" = success ]' in gate["run"]
    assert gate["env"]["CHANGES"] == "${{ needs.changes.result }}"
