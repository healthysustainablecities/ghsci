"""Tier 2 — the impact preview lists what a run would redo, and nothing else.

The property, over drawn pairs of settings that differ in one section: every
loader a run would key differently (its params as the reuse key takes them, or
what names its source) and every indicator whose effective params or travel
mode moved is listed ``will_update``; everything downstream of those is
listed, and so is whatever read a loader the draft takes away (its run key
hashes its upstreams); and a node that is none of these is not listed at all. Then the cases a user meets.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import assume, example, given

from ghsci.assets.graph import REPORT, indicator_node, loader_node, project_graph
from ghsci.assets.impact import Built, impact
from ghsci.indicators.config import indicator_settings_identities
from ghsci.settings import (
    DatasetMetadata,
    ProjectConfig,
    RegionFromBounds,
    SourceSelection,
)
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.settings.indicators import IndicatorSettings
from ghsci.settings.urban_heat import UrbanHeatConfig
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.testing import make_population_source, make_project_config
from tests.unit.test_phase_fingerprints_follow_node_identities import (
    _BASE,
    _pairs,
    _run_keys,
)

pytestmark = pytest.mark.unit

_PHASES = ("data_preparation", "indicator_computation", "report_generation")
_FEED = SourceSelection(
    loader="gtfs_loader",
    metadata=DatasetMetadata(
        title="Feed", attribution="Agency", license="CC-BY-4.0", citations=["Feed"]
    ),
    params={"source_path": "feed.zip"},
)


def _built(config: ProjectConfig, code: str = "v1") -> dict[str, Built]:
    return {phase: Built(config, code) for phase in _PHASES}


def _listed(result: dict[str, list[Any]]) -> dict[str, Any]:
    return {a.node: a for items in result.values() for a in items}


def _loaders_reading(roles: set[str]) -> set[str]:
    """Every loader that reads one of ``roles``, transitively, by the upstreams
    the loaders declare (required or optional)."""
    from ghsci.loaders import loader_registry

    reads = {
        spec.integration_role: {*spec.upstream_loaders, *spec.optional_upstream_loaders}
        for _, spec in loader_registry.all_specs()
    }
    found: set[str] = set()
    frontier = set(roles)
    while frontier:
        new = {r for r, ups in reads.items() if ups & frontier} - found
        found |= new
        frontier = new
    return found


@given(_pairs())
# Custom areas taken away: the greenness loader read them, so it is listed.
@example(
    (
        _BASE.model_copy(update={"custom_areas": CustomAreasConfig(path="/a.gpkg")}),
        _BASE,
    )
)
def test_the_preview_lists_exactly_what_a_run_would_redo(
    pair: tuple[ProjectConfig, ProjectConfig],
) -> None:
    built, draft = pair
    try:
        before_keys, after_keys = _run_keys(built), _run_keys(draft)
        graph = project_graph(draft)
    except UnresolvableConfigError:
        assume(False)
    listed = _listed(impact(draft, _built(built), code_version="v1"))

    redo = {
        loader_node(role)
        for role in before_keys.keys() | after_keys.keys()
        if before_keys.get(role) != after_keys.get(role)
    }
    before, after = (
        indicator_settings_identities(built),
        indicator_settings_identities(draft),
    )
    moved = built.street_network.profile != draft.street_network.profile
    redo |= {indicator_node(s) for s in after if moved or before.get(s) != after[s]}
    for node in redo & set(graph.parents):
        assert listed[node].status == "will_update", node
    downstream = graph.descendants(redo)
    readers = _loaders_reading(before_keys.keys() - after_keys.keys())
    downstream |= graph.descendants(loader_node(r) for r in readers)
    downstream |= {loader_node(r) for r in readers} & set(graph.parents)
    assert downstream <= set(listed)
    report_moved = (
        listed.get(REPORT) is not None and listed[REPORT].status == "will_update"
    )
    assert set(listed) <= redo | downstream | ({REPORT} if report_moved else set())


def test_nothing_changed_lists_nothing() -> None:
    config = make_project_config()
    assert _listed(impact(config, _built(config), code_version="v1")) == {}


def test_adding_a_feed_updates_its_loader_and_checks_what_reads_stops() -> None:
    built, draft = make_project_config(), make_project_config(gtfs=[_FEED])
    listed = _listed(impact(draft, _built(built), code_version="v1"))
    assert listed[loader_node("gtfs")].status == "will_update"
    assert [n for n in listed if n.startswith("loader:")] == [loader_node("gtfs")]
    checked = {n for n, a in listed.items() if a.status == "will_check"}
    assert checked == project_graph(draft).descendants([loader_node("gtfs")]) - {REPORT}
    # The report cites the feed, so it updates in its own right.
    assert listed[REPORT].status == "will_update"


def test_removing_every_feed_updates_what_read_the_stops() -> None:
    built, draft = make_project_config(gtfs=[_FEED]), make_project_config()
    listed = _listed(impact(draft, _built(built), code_version="v1"))
    assert listed[loader_node("gtfs")].status == "will_update"
    readers = project_graph(built).descendants([loader_node("gtfs")]) - {REPORT}
    still_run = readers & set(project_graph(draft).parents)
    assert still_run <= set(listed)
    # What needed the stops is no step of the next run, so it is not counted.
    assert readers - still_run
    assert not (readers - still_run) & set(listed)


def test_a_change_to_every_indicator_lists_only_those_a_run_schedules() -> None:
    built = make_project_config()
    draft = built.model_copy(
        update={
            "street_network": built.street_network.model_copy(
                update={"profile": "walking"}
            )
        }
    )
    listed = _listed(impact(draft, _built(built), code_version="v1"))
    assert {n for n in listed if n.startswith("indicator:")} == {
        n for n in project_graph(draft).parents if n.startswith("indicator:")
    }
    assert indicator_node("sp_distance_pt_gtfs_any_m") not in listed


def test_green_space_reaches_the_indicators_that_read_its_observations() -> None:
    """Its loader writes no feature type of its own, only observations on the
    rows of others, so the edge to its readers runs through those."""
    built = make_project_config()
    stricter = built.model_copy(
        update={"green_space": GreenSpaceConfig(ndvi_threshold=0.3)}
    )
    moved = _listed(impact(stricter, _built(built), code_version="v1"))
    assert moved[loader_node("greenness")].status == "will_update"
    readers = {n for n in moved if n.startswith("indicator:")}
    # + the green space's walking distance per grid cell.
    assert len(readers) == 9
    assert {moved[n].status for n in readers} == {"will_check"}


def test_reasons_name_the_region_and_the_population_source() -> None:
    built = make_project_config()
    region = make_project_config(region=RegionFromBounds(bbox=(0.1, 0.1, 0.6, 0.6)))
    assert _listed(impact(region, _built(built), code_version="v1"))[
        loader_node("region")
    ].reason_codes == ("region_changed",)
    population = make_project_config(
        population=make_population_source(params={"source_path": "other.tif"})
    )
    assert _listed(impact(population, _built(built), code_version="v1"))[
        loader_node("raster_grid")
    ].reason_codes == ("population_source_changed",)


def test_one_indicator_override_updates_that_indicator_only() -> None:
    built = make_project_config()
    draft = built.model_copy(
        update={
            "indicators": IndicatorSettings(
                overrides={"sp_access_convenience_score": {"threshold_m": 800}}
            )
        }
    )
    listed = _listed(impact(draft, _built(built), code_version="v1"))
    updated = {n for n, a in listed.items() if a.status == "will_update"}
    assert updated == {indicator_node("sp_access_convenience_score")}
    assert listed[indicator_node("sp_access_convenience_score")].reason_codes == (
        "indicator_settings_changed",
    )


def test_a_phase_never_built_updates_all_its_nodes() -> None:
    config = make_project_config()
    built = {**_built(config), "indicator_computation": Built(None, None)}
    result = impact(config, built, code_version="v1")
    assert result["data_preparation"] == []
    assert {a.status for a in result["indicator_computation"]} == {"will_update"}
    assert {a.reason_codes for a in result["indicator_computation"]} == {
        ("missing_indicator_results",)
    }


def test_other_deployed_code_is_checked_never_called_unchanged() -> None:
    config = make_project_config()
    listed = _listed(impact(config, _built(config, code="v1"), code_version="v2"))
    assert set(listed) == set(project_graph(config).parents)
    assert {a.status for a in listed.values()} == {"will_check"}
    assert {a.reason_codes for a in listed.values()} == {("code_changed",)}


def test_a_node_whose_own_code_was_recorded_is_checked_only_if_that_code_moved() -> (
    None
):
    """A deploy moves the commit every phase recorded. A build that recorded each
    node's own code is compared node by node: only the node whose code moved is
    checked, and what reads it is checked because of it."""
    config = make_project_config()
    graph = project_graph(config)
    codes = {node: f"code-{node}" for node in graph.parents}
    moved = next(n for n in graph.order if n.startswith("indicator:"))
    built = {phase: Built(config, "v1", frozenset(codes.values())) for phase in _PHASES}

    unchanged = impact(config, built, code_version="v2", graph=graph, codes=codes)
    assert _listed(unchanged) == {}

    listed = _listed(
        impact(
            config,
            built,
            code_version="v2",
            graph=graph,
            codes={**codes, moved: "new"},
        )
    )
    assert listed[moved].reason_codes == ("code_changed",)
    assert set(listed) == {moved} | graph.descendants([moved])
    for node in graph.descendants([moved]):
        assert listed[node].reason_codes == ("upstream_output_changed",)


def test_a_change_of_green_method_updates_the_layer_and_checks_the_index() -> None:
    """The method is the layer's setting: its loader builds another raster, and green
    is checked, since it recomputes only if the layer came out different."""
    built = make_project_config()
    other = built.model_copy(
        update={"green_space": GreenSpaceConfig(method="reviewed")}
    )
    moved = _listed(impact(other, _built(built), code_version="v1"))
    assert moved[loader_node("ndvi_year")].status == "will_update"
    assert moved[loader_node("greenness")].status == "will_check"


def test_a_change_of_heat_method_updates_every_heat_loader() -> None:
    """The method is every heat loader's setting: each builds anew."""
    built = make_project_config()
    other = built.model_copy(
        update={"urban_heat": UrbanHeatConfig(method="legacy_open")}
    )
    moved = _listed(impact(other, _built(built), code_version="v1"))
    for role in ("heat_season", "landsat_hot_season", "s2_hot_season", "urban_heat"):
        assert moved[loader_node(role)].status == "will_update"


def test_a_change_of_heat_year_updates_the_season_and_checks_the_rest() -> None:
    """The year is the season's setting: the layers and the index are checked, since
    they recompute only if the season came out different."""
    built = make_project_config()
    other = built.model_copy(update={"urban_heat": UrbanHeatConfig(year=2019)})
    moved = _listed(impact(other, _built(built), code_version="v1"))
    assert moved[loader_node("heat_season")].status == "will_update"
    for role in ("landsat_hot_season", "s2_hot_season", "urban_heat"):
        assert moved[loader_node(role)].status == "will_check"
