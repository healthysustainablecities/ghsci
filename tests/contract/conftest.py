"""Backend parametrisation for the contract tier.

Every contract test runs once per entry in ``CONTRACT_BACKENDS``. Tests take the
``backend_kind`` fixture and open through ``open_backend`` rather than naming an
adapter, so which adapters are covered is decided in one place —
``tests/_support/backends.py`` — rather than in 30-odd per-file fixtures.

Scoped to this tier on purpose. The unit, integration and e2e tiers need *a*
working backend, not a conformance sweep, and running them N times over would
buy nothing for N times the wall clock; they keep using ``duckdb_backend``
directly, which still says exactly what it does.
"""

from __future__ import annotations

import pytest

from tests._support.backends import CONTRACT_BACKENDS


@pytest.fixture(params=CONTRACT_BACKENDS)
def backend_kind(request: pytest.FixtureRequest) -> str:
    """The storage backend this run of the test is exercising."""
    return str(request.param)
