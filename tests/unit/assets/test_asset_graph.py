"""Tier 2 — the asset graph is derived from the code, and complete.

Checked on a project with every optional source (GTFS and green space included):
the graph is acyclic (building it sorts it), every feature type an indicator
reads has a producer among the plan's loaders, every indicator the report draws
is in the catalog, and a GTFS change reaches exactly the indicators that read
transit stops, directly or through another indicator.

Then against the run: the indicators of the graph are the ones
``resolve_indicator_run_args`` schedules once the plan's loaders have written
what they declare, whatever optional source a project goes without.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.assets.graph import REPORT, indicator_node, loader_node, project_graph
from ghsci.assets.impact import impact
from ghsci.indicators import indicator_registry
from ghsci.indicators.metrics import (
    indicator_outputs,
    metrics_needing_timetables,
    published_metrics,
)
from ghsci.orchestration.resolver import resolve_indicator_run_args
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.orchestration.resolver.apply_resolution import (
    planned_indicator_slugs,
    planned_loader_classes,
)
from ghsci.reports.build import REPORT_SLUGS
from ghsci.settings import DatasetMetadata, ProjectConfig, SourceSelection
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.grid import LATTICE, write_layer

pytestmark = pytest.mark.unit

_POINT_WKB_HEX = "010100000000000000000000000000000000000000"  # POINT(0 0)
_FEED = SourceSelection(
    loader="gtfs_loader",
    metadata=DatasetMetadata(
        title="Feed", attribution="Agency", license="CC-BY-4.0", citations=["Feed"]
    ),
    params={"source_path": "feed.zip"},
)


def _project(
    *,
    gtfs: bool = False,
    areas: bool = False,
    report_by_areas: bool = True,
) -> ProjectConfig:
    return make_project_config(gtfs=[_FEED] if gtfs else []).model_copy(
        update={
            "custom_areas": (
                CustomAreasConfig(
                    path="/uploads/areas.gpkg", report_by_areas=report_by_areas
                )
                if areas
                else None
            ),
        }
    )


def _full_graph():  # type: ignore[no-untyped-def]
    return project_graph(_project(gtfs=True, areas=True))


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
            "ndvi_year",
            "greenness",
            "heat_season",
            "landsat_hot_season",
            "s2_hot_season",
            "urban_heat",
            "custom_areas",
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


def test_the_report_reads_the_areas_only_when_it_reports_by_them() -> None:
    by_grid = project_graph(_project(areas=True, report_by_areas=False))
    by_areas = project_graph(_project(areas=True))
    area = indicator_node("area_population")
    assert area in by_grid.parents and area not in by_grid.parents[REPORT]
    assert area in by_areas.parents[REPORT]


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


def _write_what_the_plan_writes(project: Any, config: ProjectConfig) -> None:
    """A project as a data preparation leaves it: provisioned for real, then a row
    of every feature type and a value of every key the plan's loaders write."""
    provisioned = provision_apply(config, project)
    specs = [cls.__loader_spec__ for cls in planned_loader_classes(config)]  # type: ignore[attr-defined]
    run_id, now = IngestionRunId(uuid4()), datetime.now(UTC)
    source_id = provisioned.sources["osm"]
    features = project.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=provisioned.feature_type_ids[slug],
                type_slug=slug,
                source_id=source_id,
                ingestion_run_id=run_id,
                geometry_wkb_hex=_POINT_WKB_HEX,
                source_record_ref=slug,
                attributes_json={"row": 0, "col": 0},
                valid_from=now,
            )
            for spec in specs
            for slug in spec.produces_feature_types
        ]
    )
    keys = {
        "population_total",  # the raster grid's, by its params
        *(key for spec in specs for key in spec.produces_observation_keys),
    }
    project.grid_layers.record_grid(LATTICE)
    [square] = [f for f in features if f.type_slug == "grid_cell"]
    for key in keys:
        write_layer(project, key, {square.id: 1.0})
    project.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=feature.id,
                attribute_key=key,
                value_type="numeric",
                value_numeric=1.0,
                source_id=source_id,
                ingestion_run_id=run_id,
                valid_from=now,
            )
            for feature in features
            for key in keys
            if feature.type_slug != "grid_cell"
        ]
    )


@pytest.mark.parametrize(
    ("config", "lacks"),
    [
        pytest.param(_project(), ("pt_gtfs",), id="no-gtfs"),
        pytest.param(_project(gtfs=True), (), id="gtfs"),
    ],
)
def test_the_preview_counts_the_indicators_a_run_schedules(
    tmp_path: Path, config: ProjectConfig, lacks: tuple[str, ...]
) -> None:
    with duckdb_backend(tmp_path) as db:
        project = db.open_project_backend(ProjectId(uuid4()))
        _write_what_the_plan_writes(project, config)
        steps = resolve_indicator_run_args(config, project).indicator_slugs

    assert not [slug for slug in steps if any(part in slug for part in lacks)]
    previewed = impact(config, {}, code_version="v1")["indicator_computation"]
    assert len(previewed) == len(steps)
    assert {a.node for a in previewed} == {indicator_node(slug) for slug in steps}
    assert {n for n in project_graph(config).parents if "indicator:" in n} == {
        indicator_node(slug) for slug in steps
    }


@pytest.mark.parametrize(
    ("config", "indicators"),
    [
        # mapped indicators; every project measures urban heat, its 7 are in each
        pytest.param(_project(), 39, id="no-gtfs"),
        pytest.param(_project(gtfs=True), 41, id="gtfs"),
        pytest.param(_project(gtfs=True, areas=True), 41, id="areas"),
    ],
)
def test_a_run_counts_every_indicator_it_shows_somewhere(
    config: ProjectConfig, indicators: int
) -> None:
    """Custom areas add outputs, not indicators. The run counts every published
    metric it schedules; Analysis lists the ones with a map grain (the picker's
    rule, ``upcomingTopics``), and each of the rest has a whole-city figure the
    Overview and Compare show. Today those are City area and land surface
    temperature, whose map is a layer."""
    slugs = planned_indicator_slugs(config)
    counted = set(indicator_outputs(slugs))
    grains = {
        metric.key: {g.grain for g in metric.grains if g.slug in slugs}
        for metric in published_metrics()
    }
    listed = {key for key in counted if "grid_cell" in grains[key]}
    city_only = counted - listed
    assert all("region" in grains[key] for key in city_only)
    assert city_only == {"region_area_sqkm", "urban_heat_land_surface_temp_c"}
    assert len(listed) == indicators


def test_a_metric_that_needs_timetables_has_no_figure_without_them() -> None:
    """What the web app marks is what the plan leaves out."""
    without = project_graph(_project()).parents
    with_feed = project_graph(_project(gtfs=True)).parents
    lost = {
        metric.key
        for metric in published_metrics()
        if (nodes := {indicator_node(grain.slug) for grain in metric.grains})
        & with_feed.keys()
        and not nodes & without.keys()
    }
    assert lost
    assert metrics_needing_timetables() == lost
