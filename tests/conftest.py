"""Top-level pytest config for the v2 rebuild.

Per ``docs/architecture/15_TESTING.md`` the test tiers run without
the heavyweight session-scoped fixtures the legacy conftest had
(active project, FastAPI TestClient, legacy DB manager, etc.).

M0 ships an empty conftest. Each milestone adds fixtures it needs
inside the relevant tier directory's ``conftest.py``:

- ``tests/contract/conftest.py`` — backend parameterization (M0; lives in
  ``tests/contract/test_canary.py`` for now).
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

import pathlib  # noqa: E402
from typing import Any

import pytest  # noqa: E402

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


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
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


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]) -> Any:
    """Turn "this adapter slice does not exist yet" into a precise skip.

    The Postgres adapter is being built in slices, and every contract test is
    parametrised over it (``tests/_support/backends.py``). Without this, the day
    the adapter became importable ~370 tests flipped from a skip that says what
    is missing to an ERROR that says ``NotImplementedTier`` — and the suite stops
    being usable as a progress signal while the work is unfinished.

    This hook rather than ``pytest_pyfunc_call``: the backend is built in a
    FIXTURE, so most of these are raised during setup, which a call-phase hook
    never sees. Reported at whichever phase raised.

    The type check is deliberately narrow and by name, because ``tests/`` must
    not import ``ghsci_server`` to run. A bare ``NotImplementedError`` from
    anywhere else is a real failure and still fails; only the adapter's own
    ``NotImplementedTier``, which names the slice it lacks, becomes a skip — so a
    skip line in the summary is a work item rather than noise.
    """
    report = yield
    excinfo = call.excinfo
    if excinfo is not None and type(excinfo.value).__name__ == "NotImplementedTier":
        report.outcome = "skipped"
        report.longrepr = (str(item.path), 0, f"Skipped: {excinfo.value}")
    return report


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
