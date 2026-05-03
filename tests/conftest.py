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
