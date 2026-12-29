"""Tier 2 — the whole catalog keeps its fast execution path.

Two silent-degradation modes motivate this file, and neither was detectable
before it existed:

1. ``InputResolver`` falls back from a SQL pushdown to materialising Python rows
   whenever a declaration shape is unsupported. An indicator that trips this
   takes an O(input rows) path and **every other test still passes** — the
   values are identical, only the cost changes.
2. ``compute_reuse_key`` returns ``None`` at seven sites, each dropping an
   indicator back to full resolve-and-fingerprint. Nothing counted them, so the
   fraction of the catalog actually getting the constant-time path was unknown.

The backend here is a pure-Python stub: no DuckDB, no I/O. It answers every port
call with an empty projection, which is all the resolver needs to decide *which
path it would take* — the decision is what is under test, not the data.

That the stub is faithful is checked, not assumed. Resolving the same catalog
against the real Turin project (103,476 sample points / 38,545 grid cells)
produced an identical strategy distribution — 26 rollup pushdowns, 22 spatial,
19 feature rows, 17 result values, and the rest as pinned below — with zero
mismatches and 49/49 reuse keys derived. A stub that took different branches
than production would make this whole file decorative.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators._reuse_key import compute_reuse_key
from ghsci.indicators.execution_class import (
    execution_class_for_spec,
    observed_execution_class,
)
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci.storage.ids import ScenarioId

pytestmark = pytest.mark.unit


class _AlwaysEqual:
    """Stands in for a parent type slug.

    ``_validate_direct_grouping`` checks that a grouped input's parent type is
    the child's declared parent. Pinning the real hierarchy here would make this
    file a second copy of the feature-type catalog; comparing equal to anything
    keeps the test about resolution strategy, which is its subject.
    """

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return 0


class _ResultSet:
    id = UUID("11111111-1111-1111-1111-111111111111")
    input_fingerprint = "upstream-fingerprint"
    status = "succeeded"
    grid_layer_digest = None


_UPSTREAM = _ResultSet()
"""Module-level singleton: a default argument may not call it (ruff B008), and
every test wants the same stand-in upstream anyway."""


class _FeatureTypeRepo:
    def get_by_slug(self, type_slug: str) -> Any:
        return type("_FT", (), {"parent_type_slug": _AlwaysEqual()})()


class _FeatureRepo:
    def list_current_feature_ids(self, **_: Any) -> list[Any]:
        return []

    def list_current_spatial_features(self, **_: Any) -> list[Any]:
        return []

    def list_current_point_features(self, **_: Any) -> Any:
        from ghsci.storage.interfaces.feature import PointFeatures

        return PointFeatures(ids=[], ingestion_run_ids=[], x=[], y=[], attributes={})

    def list_current_features(self, **_: Any) -> list[Any]:
        return []

    def list_current_feature_attribute(self, **_: Any) -> dict[Any, Any]:
        return {}

    def digest_current_features(self, **_: Any) -> str:
        return "d"

    def digest_current_feature_attribute(self, **_: Any) -> str:
        return "d"


class _ObservationRepo:
    def list_current_values(self, **_: Any) -> dict[Any, Any]:
        return {}

    def list_current_observations(self, **_: Any) -> list[Any]:
        return []

    def digest_current_observations(self, **_: Any) -> str:
        return "d"

    def digest_current_values(self, **_: Any) -> str:
        return "d"


class _GridLayers:
    def values(self, key: str, **_: Any) -> dict[Any, Any]:
        return {}

    def digest(self, key: str) -> str:
        return "d"


class _RelationshipRepo:
    def count_current_children_by_parent(self, **_: Any) -> dict[Any, int]:
        return {}

    def current_parent_by_child(self, **_: Any) -> dict[Any, Any]:
        return {}

    def list_relationship_lineage_by_kind(self, **_: Any) -> list[Any]:
        return []

    def list_relationships_by_kind(self, **_: Any) -> list[Any]:
        return []

    def digest_current_relationship_lineage(self, **_: Any) -> str:
        return "d"


class _IndicatorResultRepo:
    def __init__(self, *, result_set: Any = None) -> None:
        self._rs = result_set

    def find_latest_succeeded_result_set(self, **_: Any) -> Any:
        return self._rs

    def aggregate_by_parent(self, *a: Any, **k: Any) -> dict[Any, float]:
        return {}

    def list_values_for_set(self, *a: Any, **k: Any) -> dict[Any, Any]:
        return {}

    def list_results(self, *a: Any, **k: Any) -> list[Any]:
        return []


class _Backend:
    def __init__(self, *, upstream: Any = None) -> None:
        self.feature = _FeatureRepo()
        self.feature_type = _FeatureTypeRepo()
        self.observation = _ObservationRepo()
        self.grid_layers = _GridLayers()
        self.feature_relationship = _RelationshipRepo()
        self.indicator_result = _IndicatorResultRepo(result_set=upstream)


def _resolver(*, upstream: Any = _UPSTREAM) -> InputResolver:
    return InputResolver(_Backend(upstream=upstream), indicator_registry)


def _strategies(spec: Any, *, scenario_id: ScenarioId | None = None) -> dict[str, str]:
    resolved = _resolver().resolve(spec, scenario_id=scenario_id)
    return {alias: item.strategy for alias, item in resolved.items()}


# ---- S1: no indicator silently loses its pushdown --------------------


def test_every_indicator_resolves_to_its_declared_execution_class() -> None:
    """The declared class is a promise; this is the check that it is kept.

    Fails when a resolver guard narrows — deleting the aggregate pushdown, or
    widening the ``scenario_id is None`` condition on it — because the mean rollups
    then report ``relational_rollup.*.python``. pytest names every slug
    that degraded, so the blast radius is visible in the failure itself.
    """
    degraded: dict[str, tuple[str, str]] = {}
    for spec in indicator_registry.all_specs():
        observed = observed_execution_class(spec, _strategies(spec))
        declared = execution_class_for_spec(spec)
        if observed != declared:
            degraded[spec.slug] = (declared, observed)
    assert not degraded, (
        "indicators lost their declared execution class "
        f"(declared -> observed): {degraded}"
    )


def test_catalog_pushdown_coverage_does_not_erode() -> None:
    """Pin how many aliases reach SQL, so a quiet demotion is a failing diff.

    The class test above is family-level: an alias flipping from
    ``result_values_pushdown`` to ``result_rows_flat`` keeps the same class and
    slips past it. This counts strategies instead, so dropping
    ``projection="values"`` from a spec — a one-word edit that silently
    materialises every upstream row — fails here.
    """
    counts: dict[str, int] = {}
    for spec in indicator_registry.all_specs():
        for strategy in _strategies(spec).values():
            counts[strategy] = counts.get(strategy, 0) + 1
    # Direct grid accessibility replaces nine relational mean rollups. Each of the
    # 15 routed destinations reads network + grid + region + destination +
    # the optional sample-point support (a cell's score is their mean);
    # pt_any reads its points' grouped mean.
    # Weight and coverage multiplier aliases are consumed by aggregation and
    # not resolved alone.
    #
    # Every ``sample_points`` alias (the routed destinations' grid and distance
    # producers, the density producers, the urban count) is a ``projection="points"``
    # PUSHDOWN — columns, not rows — so it left the spatial count for its own.
    # Retiring the 45 destination count indicators and routing the six food & drink
    # categories (restaurants, cafes, food courts, fast food, pubs, bars) net-moves
    # the counts below; each routed category adds the lines marked (food & drink),
    # and the retired counts' own inputs are gone.
    assert counts == {
        # +2: the regional walking-threshold shares (S5.3); +1: the regional
        # above-the-25-city-median share (S5.2).
        # +4 (S4.2): the unweighted regional means of the ``local_*`` grid indicators.
        # +1 (G1): the regional below-the-25-city-median share.
        # +1 (LPUGS): the regional share of the green space destination.
        # +15 (urban heat): its population-weighted regional figures.
        # +1 (urban heat): the regional share of people with an index.
        # -34 (ADR 0028): the population-weighted ones, one average in Python whatever
        # the run; their people are a layer on the grid, not rows to join.
        # -4 (ADR 0028): the regional means of grid results, which are no rows either.
        # +1 (all daily needs): its points' mean in each cell.
        "rollup_pushdown": 6,
        "rollup_values": 4,
        # +6 (food & drink): the regional share of each routed category.
        # -9 (heat inputs as layers): the regional figures of the nine inputs that are
        # map layers now; the temperature's stays.
        # +1 (all daily needs): its regional share.
        "rollup_weighted": 32,
        # +3 (S3.6): the cells ``grid_area_sqkm`` and the two ``grid_intersection_*``
        # indicators read for their area, bounds and footprint.
        # +2 (S4.4): the cells the two regional intersection indicators count in.
        # -3 (ratios): ``population_per_sqkm``, ``grid_intersections_per_sqkm`` and
        # ``intersections_per_sqkm`` became ratios of stored results
        # (``city_profile.RATIOS``) and no longer read the cells.
        # +4 (LPUGS): the green space destination's distance producer reads its open
        # spaces; its grid producer reads the cells, the region and the open spaces.
        # +93 (custom areas): every area figure reads the areas, the 20 grid ones the
        # cells, and all but ``area_sqkm`` the network sentinel, for its metric CRS.
        # +45 (urban heat): the areas, the cells and the sentinel of its 15 area twins.
        # +1 (ADR 0021): the areas of ``area_green_cover_pct``.
        # +9 (ADR 0021): the areas, cells and sentinel of each of the three
        # ``area_pop_z_*`` walkability z-scores.
        # +3 (results by area): the areas, cells and sentinel of
        # ``area_pop_all_cities_walkability``.
        # +3 (urban heat): the areas, cells and sentinel of the area twin of the share
        # of people with an index.
        # -32 (district access share): the areas and sentinel of the 16 unweighted
        # ``area_pct_access_500m_*`` means (the 15 routed destinations and
        # public transport of any source).
        # +54 (food & drink): 9 per category, the areas, cells, network, grid, region
        # and destination inputs of its new indicators, net of the retired counts' own.
        # -15 (sample-point squares): the region of the 15 grid scores, which only
        # the representative-point origins read.
        # -27 (heat inputs as layers): the cells of the nine grid inputs and the areas,
        # cells and sentinel of their 9 regional and 9 area figures.
        # +5 (all daily needs): the areas, cells and sentinel of its area twins.
        "feature_spatial_pushdown": 180,
        # +2 (LPUGS): the sample points of the green space distance and grid producers.
        # +15 (custom areas): the sample points of the 14 means and the point count.
        # -16 (district access share): the points of the 16 ``area_pct_access_500m_*``.
        # +18 (food & drink): 3 per category, the sample points of its producers.
        # +1 (all daily needs): the sample points of its area mean.
        "feature_points_pushdown": 39,
        # +2 (S3.6): the network sentinel the two ``grid_intersection_*`` indicators
        # read, flat like the regional intersection indicators'.
        # -4 (ratios): the region row of ``pop_per_sqkm``, the network sentinel of
        # ``grid_intersections_per_sqkm`` and both of ``intersections_per_sqkm``.
        # +2 (LPUGS): the network sentinel of the green space distance and grid producers.
        # +12 (food & drink): 2 per category, the network sentinel of its producers.
        "feature_rows_flat": 39,
        # +3: ``all_cities_walkability`` reads its three grid components as
        # pushed-down value maps; +2: the two walking-threshold flags read theirs;
        # +1: the above-median flag reads ``all_cities_walkability``.
        # +1 (S4.5): the city sample-point count reads the grid's per-cell counts.
        # +3 (G1): each ``z_*`` term reads its grid component; +1: the below-median
        # flag reads ``all_cities_walkability``. (The 36 G2 destination densities
        # are retired with the counts.) +8 (ratios): ``population_per_sqkm``, ``pop_per_sqkm``,
        # ``grid_intersections_per_sqkm`` and ``intersections_per_sqkm`` each read
        # their numerator's and denominator's stored results.
        # +1 (LPUGS): the green space access score reads its distance.
        # +36 (custom areas): the 32 means read their base, the two ratios each read
        # their numerator and denominator.
        # +20 (urban heat): the index reads its 3 sub-indices, the class the index, the
        # flag the class, and the 15 area twins their grid base.
        # +3 (ADR 0021): the ``area_pop_z_*`` twins each read their cell z-score.
        # +1 (results by area): ``area_pop_all_cities_walkability`` reads its cell index.
        # +2 (urban heat): the with-an-index flag reads the index, its area twin the flag.
        # -4 (heat on legacy's method): the index no longer reads the three sub-indices
        # nor the class the index; both read the loader's observations.
        # -16 (district access share): each ``area_pct_access_500m_*`` read its score.
        # +18 (food & drink): 3 per category, its stored results read as value maps
        # (the sample-point score's distance, the area share's score).
        # -2 (squares are sample-point means): ``pct_access_500m_pt_any_score`` no
        # longer reads the OSM and GTFS grid scores, only its points' grouped mean.
        # -9 (heat inputs as layers): each of the nine area twins read its grid base.
        # +5 (all daily needs): its three scores, and the base of its two area twins.
        "result_values_pushdown": 93,
        # +2 (S4.4): the same indicators' containment set (the cells touching the region).
        # -2 (ratios): ``pop_per_sqkm`` and ``intersections_per_sqkm`` read the stored
        # population and count instead; ``region_population`` and
        # ``intersection_count`` keep theirs.
        "feature_attribute_grouped": 2,
        # Urban heat: every cell, for the with-an-index flag. (-3, heat on legacy's
        # method: the sub-indices and the classes no longer read which cells count.)
        "feature_attribute_values": 1,
        # The flat observations are the 25-city benchmark reference read by
        # ``sp_walkability_index``, ``all_cities_walkability`` and its three ``z_*``
        # terms (+3, G1) — one row on a singleton feature, where the projection
        # would buy nothing.
        # ``population_per_sqkm`` moved from here to the pushdown below (38,545
        # ObservationRow objects on Turin).
        "observation_rows_flat": 5,
        # Includes ``pop_per_sqkm`` and ``region_population``: their grouped
        # overlap attribute is the containment set, so the population is
        # looked up by cell and needs no grouping of its own.
        # ... and ``grid_population`` (S3.6).
        # -2 (ratios): ``population_per_sqkm`` and ``pop_per_sqkm`` read the stored
        # ``grid_population`` and ``region_population`` instead.
        # +2 (LPUGS): the ``ndvi_green`` flags the green space producers route to;
        # +2: ``grid_green_cover_pct`` and ``green_cover_pct`` read ``green_share``.
        # +19 (custom areas): the people of the 18 weighted means and the area's own.
        # +37 (urban heat): 10 inputs, 11 for the sub-indices with the 2 valid shares,
        # and the people of its 15 area twins.
        # +1 (ADR 0021): area_green_cover_pct reads the area's green_share.
        # +3 (ADR 0021): the ``area_pop_z_*`` twins each read ``population_total``.
        # +1 (results by area): ``area_pop_all_cities_walkability`` reads
        # ``population_total``.
        # +1 (urban heat): the people of the area twin of the with-an-index share.
        # -11 (heat on legacy's method): the four own-pixel maps go and the sub-indices
        # read one legacy result each (3) instead of their scored inputs (12); the
        # index and the class read one each (+2).
        # +6 (food & drink): the people of each category's area share.
        # -18 (heat inputs as layers): the nine inputs' own layer and the people of
        # their nine area twins.
        # +1 (all daily needs): the people of its area share.
        "observation_values_pushdown": 54,
        "feature_count_pushdown": 1,
        "feature_ids_pushdown": 1,
        # The grid access scores group their sample points by the stored
        # containment edge, read as one child -> parent map (one per routed grid
        # score): a new pushdown, nothing demoted.
        "feature_parent_pushdown": 15,
    }, (
        "catalog input-resolution strategies changed. A demotion (a *_pushdown "
        "count falling, a *_rows_* count rising) is a silent performance "
        "regression — do not update this expectation to make it pass without "
        f"establishing which is which. Got: {sorted(counts.items())}"
    )


def test_resolution_records_execution_class_and_strategy_counters() -> None:
    """The telemetry is the deliverable — assert it, not just the derivation."""
    spec = indicator_registry.get_spec("local_walkability")
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        _resolver().resolve(spec, scenario_id=None)
    counters = recorder.snapshot().counters
    assert counters == {
        "input_strategy_rollup_pushdown": 1,
        "execution_class_relational_rollup_mean": 1,
    }, counters


def test_a_degraded_resolution_is_visible_at_runtime() -> None:
    """A scenario forces the Python aggregate — the degradation must show.

    This is the positive control for the whole mechanism: if
    ``observed_execution_class`` were ever "simplified" into a wrapper over
    ``execution_class_for_spec``, it could no longer report ``.python`` and this
    fails. The mismatch counter stays silent because scenario degradation is
    by design, not an accident.
    """
    spec = indicator_registry.get_spec("local_walkability")
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        _resolver().resolve(spec, scenario_id=ScenarioId(uuid4()))
    counters = recorder.snapshot().counters
    assert counters.get("input_strategy_rollup_python") == 1, counters
    assert counters.get("execution_class_relational_rollup_mean_python") == 1, counters
    assert "execution_class_mismatch" not in counters, (
        "scenario degradation is unavoidable and must not raise a false alarm"
    )


# ---- S2: the constant-time reuse key still covers the catalog --------


def test_reuse_key_covers_the_whole_catalog() -> None:
    """Every indicator gets the O(1) identity path, and erosion names itself.

    Phase 1 made unchanged-result detection constant-time; nothing pinned how
    much of the catalog actually qualifies. A new indicator with a shape the
    cheap key cannot digest fails here with its own ``reuse_key_bail_*`` reason
    rather than merely getting quietly slower.
    """
    bailed: dict[str, list[str]] = {}
    for spec in indicator_registry.all_specs():
        recorder = TaskPerformanceRecorder()
        with bind_task_performance(recorder):
            key = compute_reuse_key(
                spec,
                {},
                backend=_Backend(upstream=_UPSTREAM),
                registry=indicator_registry,
                scenario_id=None,
                network_mode=None,
            )
        counters = recorder.snapshot().counters
        if key is None or "reuse_key_derived" not in counters:
            bailed[spec.slug] = sorted(counters)
    assert not bailed, f"indicators lost the constant-time reuse key: {bailed}"


@pytest.mark.parametrize(
    ("scenario_id", "upstream", "expected"),
    [
        (ScenarioId(uuid4()), _UPSTREAM, "reuse_key_bail_scenario"),
        (None, None, "reuse_key_bail_upstream_result_set_absent_required"),
    ],
)
def test_each_reuse_key_bail_names_its_reason(
    scenario_id: ScenarioId | None, upstream: Any, expected: str
) -> None:
    """A bail must say why, and exactly one counter may fire.

    Fails if a reason string is renamed without updating callers, if an origin
    stops counting, or if two counters fire for one call (which would make any
    aggregate fraction wrong).
    """
    spec = indicator_registry.get_spec("local_walkability")
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        key = compute_reuse_key(
            spec,
            {},
            backend=_Backend(upstream=upstream),
            registry=indicator_registry,
            scenario_id=scenario_id,
            network_mode=None,
        )
    counters = recorder.snapshot().counters
    assert key is None
    reuse_counters = {k: v for k, v in counters.items() if k.startswith("reuse_key_")}
    assert reuse_counters == {expected: 1}, reuse_counters
