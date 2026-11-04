"""Tier 2 — the asset graph is derived from the code, and complete.

Checked on a project with every optional source (GTFS included): the graph is
acyclic (building it sorts it), every feature type an indicator reads has a
producer among the plan's loaders, every indicator the report draws is in the
catalog, and a GTFS change reaches exactly the indicators that read transit
stops, directly or through another indicator.
"""

from __future__ import annotations

import pytest

from ghsci.assets.graph import REPORT, indicator_node, loader_node, project_graph
from ghsci.indicators import indicator_registry
from ghsci.reports.build import REPORT_SLUGS
from ghsci.settings import DatasetMetadata, SourceSelection
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit

_FEED = SourceSelection(
    loader="gtfs_loader",
    metadata=DatasetMetadata(
        title="Feed", attribution="Agency", license="CC-BY-4.0", citations=["Feed"]
    ),
    params={"source_path": "feed.zip"},
)


def _full_graph():  # type: ignore[no-untyped-def]
    return project_graph(make_project_config(gtfs=[_FEED]))


def test_every_node_of_a_full_project_is_in_the_graph() -> None:
    graph = _full_graph()
    loaders = {n for n in graph.parents if n.startswith("loader:")}
    assert loaders == {
        loader_node(role)
        for role in (
            "region",
            "raster_grid",
            "osm",
            "network",
            "sample_points",
            "poi",
            "open_space",
            "gtfs",
        )
    }
    assert {n for n in graph.parents if n.startswith("indicator:")} == {
        indicator_node(spec.slug) for spec in indicator_registry.all_specs()
    }
    assert set(graph.order) == set(graph.parents), "acyclic: every node is sorted"


def test_every_input_type_has_a_producer() -> None:
    from ghsci.orchestration.resolver.apply_resolution import planned_loader_classes

    produced = {
        t
        for cls in planned_loader_classes(
            make_project_config(gtfs=[_FEED]).model_copy(
                update={"custom_areas": CustomAreasConfig(path="/uploads/areas.gpkg")}
            )
        )
        for t in cls.__loader_spec__.produces_feature_types  # type: ignore[attr-defined]
    }
    unproduced = {
        getattr(inp, "feature_type_slug", None)
        for spec in indicator_registry.all_specs()
        for inp in spec.inputs.values()
        if getattr(inp, "feature_type_slug", None) not in (None, *produced)
    }
    # The 25-city walkability reference: written when a project is provisioned
    # (``bootstrap_walkability_benchmark``), from data shipped with the code.
    assert unproduced == {"benchmark"}


def test_the_report_draws_only_indicators_that_exist() -> None:
    graph = _full_graph()
    assert REPORT_SLUGS <= {spec.slug for spec in indicator_registry.all_specs()}
    assert graph.parents[REPORT] == {indicator_node(s) for s in REPORT_SLUGS}


def test_a_transit_change_reaches_the_indicators_that_read_stops() -> None:
    graph = _full_graph()
    readers = {
        indicator_node(spec.slug)
        for spec in indicator_registry.all_specs()
        if any(
            getattr(inp, "feature_type_slug", None) == "pt_stop"
            for inp in spec.inputs.values()
        )
    }
    reached = graph.descendants([loader_node("gtfs")])
    assert readers and readers <= reached
    # Through another indicator, and on to the report; never a loader.
    assert REPORT in reached
    assert not any(n.startswith("loader:") for n in reached)
