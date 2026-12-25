"""The indicator list projects the catalog once, and still follows the registry."""

from __future__ import annotations

from ghsci.api.indicator_service import _active_definitions
from ghsci.indicators import indicator_registry


def test_the_catalog_is_projected_once_and_follows_a_registration() -> None:
    first = _active_definitions()
    assert _active_definitions() is first

    slug = first[0].slug
    kernel = indicator_registry.get(slug)
    indicator_registry.unregister(slug)
    try:
        assert slug not in {row.slug for row in _active_definitions()}
    finally:
        indicator_registry.register(kernel)
    assert {row.slug for row in _active_definitions()} == {row.slug for row in first}
