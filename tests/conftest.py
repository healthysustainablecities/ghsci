"""Top-level pytest config for the v2 rebuild.

Per ``docs/architecture/15_TESTING.md`` the test tiers run without
the heavyweight session-scoped fixtures the legacy conftest had
(active project, FastAPI TestClient, legacy DB manager, etc.).

M0 ships an empty conftest. Each milestone adds fixtures it needs
inside the relevant tier directory's ``conftest.py``:

- ``tests/_support/backends.py`` — backend parameterization for the contract
  tier.
- ``tests/integration/conftest.py`` — fixture-asset paths (M5+).
- ``tests/e2e/conftest.py`` — temporary project DB + FastAPI client (M5+).

A single global conftest at this level is intentionally minimal so the
test tiers stay independent — adding a global fixture costs every tier
and creates the same coupling the legacy conftest had.
"""


# --- tier marker enforcement -------------------------------------------------
#
# Every `make test-*` target selects on a tier marker AND a directory
# (`-m unit tests/unit`, `-m contract tests/contract`, …). A test whose marker is
# missing, or disagrees with the directory it lives in, is therefore selected by
# NO target: it is collected by a bare `pytest` run, counted as passing, and never
# executed by the gate or by CI.
#
# That had happened to 318 tests — 316 unmarked under `tests/unit`, plus two under
# `tests/integration` marked `unit`. `--strict-markers` does not catch it: it
# validates that a marker is DECLARED, never that a test carries one.
#
# Silently-unrun tests are worse than absent ones, because they are counted as
# assurance. This matters more from here on: the two-edition programme (ADR 0007)
# rests on the contract suite proving two adapters behave identically, and a suite
# that can quietly drop tests cannot carry that claim.
#
# So the tier is derived from the directory rather than restated per file, and a
# marker that contradicts the directory is a collection ERROR rather than a
# silent skip. Orthogonal markers (network, slow, sweep, asyncio) are untouched.

import logging  # noqa: E402
import pathlib  # noqa: E402
from collections.abc import Callable, Iterator  # noqa: E402
from typing import TYPE_CHECKING  # noqa: E402

import pytest  # noqa: E402

from ghsci.code_version import CODE_VERSION_ENV, code_version  # noqa: E402

if TYPE_CHECKING:
    from ghsci.storage.sqlite.backend import SqliteControlPlane

# Under GitHub Actions a failed test is also written as an annotation, so the
# checks tab names it: see tests/_support/github_annotations.py.
from tests._support.github_annotations import (  # noqa: E402, F401
    pytest_runtest_logreport,
    pytest_sessionfinish,
)

# Each test file's seconds, for the shard weights (tests/_support/shard_times.py).
pytest_plugins = ["tests._support.shard_times"]

_TIER_BY_DIRECTORY = {
    "decorator": "decorator",
    "unit": "unit",
    "contract": "contract",
    "integration": "integration",
    "e2e": "e2e",
    "perf": "performance",
}
_TIERS = frozenset(_TIER_BY_DIRECTORY.values())
_TESTS_ROOT = pathlib.Path(__file__).parent


def _tier_for(item: pytest.Item) -> str | None:
    """The tier a test's location implies, or None outside the tier directories."""
    try:
        relative = pathlib.Path(str(item.path)).relative_to(_TESTS_ROOT)
    except ValueError:  # pragma: no cover - a test collected from outside tests/
        return None
    return _TIER_BY_DIRECTORY.get(relative.parts[0]) if relative.parts else None


@pytest.hookimpl(wrapper=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> Iterator[None]:
    """Tier markers before `-m` deselects on them (the `yield`), the shard after."""
    mismarked: list[str] = []
    for item in items:
        expected = _tier_for(item)
        if expected is None:
            continue
        carried = {m.name for m in item.iter_markers()} & _TIERS
        if not carried:
            item.add_marker(getattr(pytest.mark, expected))
        elif carried != {expected}:
            mismarked.append(
                f"{item.nodeid}: marked {sorted(carried)} but lives under "
                f"tests/{expected}/ — no `make test-*` target selects it"
            )
    if mismarked:
        raise pytest.UsageError(
            "tier marker disagrees with directory:\n  " + "\n  ".join(mismarked)
        )
    yield
    _keep_this_shard(config, items)


# --- CI shards ------------------------------------------------------------------
#
# GHSCI_TEST_SHARD=i/n keeps the i-th of n parts of the collected tests (ci.yml
# runs each Python tier on several runners). After `-m` has deselected what this
# run leaves out, so the parts are even in the tests that run. Whole files, so a
# module's expensive fixtures are built in one shard only; the heaviest files
# first, each to the lightest part so far. A file weighs its seconds in
# tests/shard_weights.json (`make shard-weights` refreshes it from a CI run); a
# file not in it weighs its test count times the seconds per test of the files
# that are. Every xdist worker computes the same parts from the same collection.

_SHARD_WEIGHTS = _TESTS_ROOT / "shard_weights.json"


def shard_files(
    counts: dict[str, int], parts: int, seconds: dict[str, float] | None = None
) -> dict[str, int]:
    """Each file's part (0-based): heaviest first, to the lightest part."""
    seconds = {p: s for p, s in (seconds or {}).items() if p in counts}
    known = sum(counts[p] for p in seconds)
    per_test = sum(seconds.values()) / known if known else 1.0
    weight = {p: seconds.get(p, counts[p] * per_test) for p in counts}
    load = [0.0] * parts
    assigned: dict[str, int] = {}
    for path in sorted(counts, key=lambda p: (-weight[p], p)):
        part = load.index(min(load))
        assigned[path] = part
        load[part] += weight[path]
    return assigned


def _keep_this_shard(config: pytest.Config, items: list[pytest.Item]) -> None:
    import json
    import os
    from collections import Counter

    shard = os.environ.get("GHSCI_TEST_SHARD")
    if not shard:
        return
    index, parts = (int(n) for n in shard.split("/"))
    if not 1 <= index <= parts:
        raise pytest.UsageError(f"GHSCI_TEST_SHARD={shard}: want i/n with 1 <= i <= n")
    seconds = json.loads(_SHARD_WEIGHTS.read_text()) if _SHARD_WEIGHTS.exists() else {}
    counts = Counter(item.nodeid.split("::")[0] for item in items)
    assigned = shard_files(counts, parts, seconds)
    keep: list[pytest.Item] = []
    drop: list[pytest.Item] = []
    for item in items:
        mine = assigned[item.nodeid.split("::")[0]] == index - 1
        (keep if mine else drop).append(item)
    config.hook.pytest_deselected(items=drop)
    items[:] = keep


# --- local Postgres auto-detection -------------------------------------------
#
# The Postgres legs of the contract and integration suites gate on
# ``GHSCI_TEST_POSTGRES_DSN`` and skip without it — which, on a machine with a
# perfectly good local cluster, means the server edition goes silently
# untested. So when the variable is unset, probe the conventional local test
# database once and adopt it if it answers. An explicit value always wins,
# and an explicitly EMPTY value forces the skips, so nothing here removes the
# operator's say.
#
# The probe connects to the DATABASE rather than checking the port: an
# unrelated cluster on 5432 without a ``ghsci_test`` database would otherwise
# turn every gated test into a fixture ERROR instead of a skip. Module level
# rather than ``pytest_configure`` so each xdist worker resolves it the same
# way for the price of one sub-millisecond loopback connect.

_LOCAL_TEST_POSTGRES_DSN = "postgresql://127.0.0.1:5432/ghsci_test"


def _adopt_local_postgres_if_present() -> None:
    import os

    if "GHSCI_TEST_POSTGRES_DSN" in os.environ:
        return
    try:
        import psycopg

        with psycopg.connect(_LOCAL_TEST_POSTGRES_DSN, connect_timeout=1):
            pass
    except Exception:  # no psycopg, no cluster, or no test database: keep skipping
        return
    os.environ["GHSCI_TEST_POSTGRES_DSN"] = _LOCAL_TEST_POSTGRES_DSN


_adopt_local_postgres_if_present()


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    """Once per run, before any xdist worker exists: stop the run if it must
    cover Postgres and cannot (``GHSCI_REQUIRE_POSTGRES``), then drop the test
    schemas that killed runs left behind (``tests/_support/schema_sweep.py``).
    A worker would sweep while its siblings' schemas are live."""
    import os
    import sys

    if hasattr(session.config, "workerinput"):
        return
    # DuckDB's spatial extension, fetched once before the workers exist: each
    # would otherwise download it into the same (on CI, empty) HOME at once.
    from ghsci.storage.duckdb.connection import preinstall_spatial

    preinstall_spatial()
    if os.environ.get("GHSCI_REQUIRE_POSTGRES"):
        from tests._support.backends import postgres_requirement_unmet

        unmet = postgres_requirement_unmet()
        if unmet:
            pytest.exit(unmet, returncode=pytest.ExitCode.USAGE_ERROR)
    from tests._support.backends import postgres_app_requirement_unmet

    unmet = postgres_app_requirement_unmet()
    if unmet:
        pytest.exit(unmet, returncode=pytest.ExitCode.USAGE_ERROR)
    dsn = os.environ.get("GHSCI_TEST_POSTGRES_DSN")
    if not dsn:
        return
    from tests._support.schema_sweep import sweep

    try:
        swept = sweep(dsn)
    except Exception as exc:  # housekeeping must never fail the run it precedes
        sys.stderr.write(f"orphaned test schemas not swept: {exc}\n")
        return
    if swept:
        sys.stderr.write(f"swept {swept} orphaned test schemas\n")


# --- isolation from a host that is itself a deployment -----------------------
#
# Two settings resolve to machine-global ABSOLUTE paths: `auth.sentinel_path`
# defaults to /opt/ghsci/.auth-enforced, and `default_env_paths()` reads
# `GHSCI_APP_DIR/.env` with GHSCI_APP_DIR defaulting to /opt/ghsci. On an
# ordinary laptop neither exists and the suite is hermetic by accident. On a
# machine that IS a GHSCI deployment — the server, now that CI and the release
# gate both run there — the suite reads PRODUCTION's activation sentinel and
# .env, and tests fail with statements that are true of the host and say
# nothing about the code. That cost two deploys and a CI run before it was
# understood.
#
# Redirect both at an empty directory, unless the caller has already chosen —
# `setdefault`, so a test's own monkeypatch and a deliberate override both
# still win. Module level, like the postgres adoption above, so each xdist
# worker resolves it the same way.


def _isolate_from_any_local_deployment() -> None:
    import atexit
    import os
    import shutil
    import tempfile

    if "GHSCI_APP_DIR" not in os.environ:
        app_dir = tempfile.mkdtemp(prefix="ghsci-test-app-")
        atexit.register(shutil.rmtree, app_dir, True)
        os.environ["GHSCI_APP_DIR"] = app_dir
    os.environ.setdefault(
        "GHSCI_AUTH__SENTINEL_PATH",
        os.path.join(os.environ["GHSCI_APP_DIR"], ".auth-enforced"),
    )


_isolate_from_any_local_deployment()


# --- a failing logging handler fails the run ---------------------------------
#
# A handler that raises never fails anything: ``logging.Handler.handleError``
# prints ``--- Logging error ---`` and a traceback to stderr, and the program
# carries on. Pytest captures that print with the test that was running — unless
# a background thread logs between tests, while capture is suspended, and it
# lands among the progress dots of a run that reports every test passed. That is
# how a root handler bound to a test's closed ``capsys`` stream (see
# ``ghsci.observability._StderrHandler``) went unnoticed: 26 to 52 such errors
# per e2e run, visible only now and then.
#
# So every call is recorded, still printed, and fails the session — of each xdist
# worker — at its end, naming the logger, the thread and the test it hit.


@pytest.fixture(scope="session", autouse=True)
def _logging_errors_fail_the_run() -> Iterator[None]:
    import os
    import sys
    import threading

    failures: list[str] = []
    print_logging_error = logging.Handler.handleError

    def record_logging_error(
        handler: logging.Handler, record: logging.LogRecord
    ) -> None:
        failures.append(
            f"{record.name} on {threading.current_thread().name} during "
            f"{os.environ.get('PYTEST_CURRENT_TEST', 'no test')}: "
            f"{sys.exc_info()[1]!r} in {handler!r}"
        )
        print_logging_error(handler, record)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(logging.Handler, "handleError", record_logging_error)
        yield
    assert not failures, (
        f"{len(failures)} logging handler error(s) (--- Logging error ---):\n  "
        + "\n  ".join(failures)
    )


# --- property-based tests (Hypothesis) ----------------------------------------
#
# One profile for every tier, derandomised: the same commit draws the same
# examples on every machine, so a red property test is reproducible from the CI
# log alone, as every other test here is. No deadline: the runner shares its host,
# and a slow draw there says nothing about the code. A local hunt for new
# counterexamples can opt out with HYPOTHESIS_PROFILE=explore.
def _load_hypothesis_profile() -> None:
    import os

    from hypothesis import settings

    settings.register_profile("ci", derandomize=True, deadline=None)
    settings.register_profile("explore", deadline=None, max_examples=2000)
    settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


_load_hypothesis_profile()


@pytest.fixture
def plane(tmp_path: pathlib.Path) -> Iterator["SqliteControlPlane"]:
    """An ephemeral control plane, for tests that drive ``Orchestrator`` through
    ``tests._support.progress.plane_progress``."""
    from ghsci.storage.sqlite.backend import SqliteControlPlane

    control = SqliteControlPlane(tmp_path / "control.sqlite")
    try:
        yield control
    finally:
        control.close()


@pytest.fixture
def release(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    """Name the app's version: a server or an engine made after it is that version."""

    def install(version: str) -> None:
        monkeypatch.setenv(CODE_VERSION_ENV, version)
        code_version.cache_clear()

    yield install
    monkeypatch.undo()
    code_version.cache_clear()
