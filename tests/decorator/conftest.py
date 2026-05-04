"""Tier 1 fixtures.

Decorator-time tests register loaders / indicators against the
process-global registries. This conftest snapshots those registries
before each test and restores them after, so tests don't pollute one
another (a common source of "passes alone, fails in suite" problems).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _clean_registries() -> Iterator[None]:
    """Snapshot + restore the loader and indicator process-global
    registries around every decorator-tier test."""
    from ghsci.indicators import indicator_registry
    from ghsci.loaders import loader_registry

    saved_loaders = dict(loader_registry._loaders)  # noqa: SLF001 — test fixture
    saved_indicators = dict(indicator_registry._kernels)  # noqa: SLF001
    loader_registry._loaders.clear()  # noqa: SLF001
    indicator_registry._kernels.clear()  # noqa: SLF001
    try:
        yield
    finally:
        loader_registry._loaders.clear()  # noqa: SLF001
        loader_registry._loaders.update(saved_loaders)  # noqa: SLF001
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(saved_indicators)  # noqa: SLF001
