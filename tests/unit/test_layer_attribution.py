"""Attribution reaches the layers manifest — the ODbL obligation, tested."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ghsci.api.layers_service import _source_attributions

pytestmark = pytest.mark.unit


def _backend(rows: list[object] | Exception) -> object:
    class _Catalog:
        def list(self) -> list[object]:
            if isinstance(rows, Exception):
                raise rows
            return rows

    return SimpleNamespace(source_catalog=_Catalog())


def test_attributions_are_deduplicated_and_sorted() -> None:
    rows = [
        SimpleNamespace(attribution="© OpenStreetMap contributors", title="OSM"),
        SimpleNamespace(attribution="© OpenStreetMap contributors", title="OSM again"),
        SimpleNamespace(attribution="City of Somewhere GTFS", title="Feed"),
    ]
    assert _source_attributions(_backend(rows)) == [
        "City of Somewhere GTFS",
        "© OpenStreetMap contributors",
    ]


def test_a_source_without_an_attribution_falls_back_to_its_title() -> None:
    rows = [SimpleNamespace(attribution=None, title="GHS-POP R2023A")]
    assert _source_attributions(_backend(rows)) == ["GHS-POP R2023A"]


def test_blank_credits_are_dropped_not_rendered_as_empty_lines() -> None:
    rows = [
        SimpleNamespace(attribution="  ", title=""),
        SimpleNamespace(attribution="Real", title="x"),
    ]
    assert _source_attributions(_backend(rows)) == ["Real"]


def test_a_catalog_read_failure_still_renders_the_map() -> None:
    assert _source_attributions(_backend(RuntimeError("db locked"))) == []
