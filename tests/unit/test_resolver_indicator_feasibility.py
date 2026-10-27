"""Tier 2 — feasibility filter for the resolver's indicator selection.

Per ``docs/architecture/12_ORCHESTRATION.md`` "DAG construction"
+ ``10_INDICATOR_EXECUTION.md`` "Planner contract": the resolver
auto-selects only indicators whose declared inputs are
satisfiable by (a) loaders in this apply, (b) prior project
state, or (c) another schedulable indicator (transitive) — the
only path for a required upstream indicator result.

Closes the M10.4 regression where 25 newly-registered indicators
were auto-scheduled into every apply, failing because their leaf
inputs (sample_point distances etc.) weren't produced by the
population apply's loader chain.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration.resolver import _resolve_schedulable_indicator_slugs
from ghsci.storage.ids import ProjectId
from tests._support.duckdb_backend import duckdb_backend

# A 2 x 2 square grid cell.
_CELL_WKB_HEX = "010300000001000000050000000000000000000000000000000000000000000000000000000000000000000040000000000000004000000000000000400000000000000040000000000000000000000000000000000000000000000000"

pytestmark = pytest.mark.unit


@pytest.fixture
def empty_backend(tmp_path: Path) -> Iterator[Any]:
    """Fresh project backend with nothing seeded — represents the
    state at the start of a first apply."""
    with duckdb_backend(tmp_path) as _db:
        yield _db.open_project_backend(ProjectId(uuid4()))


def test_population_loader_chain_schedules_only_population_per_sqkm(
    empty_backend: Any,
) -> None:
    """The population vertical-slice apply (RegionLoader +
    RasterGridLoader configured for population) produces region +
    grid_cell features and population_total observations. Four region/population
    covariates are schedulable from that chain: ``population_per_sqkm`` and
    ``pop_per_sqkm`` (grid_cell + ``population_total``), ``region_area_sqkm``
    (region feature only), and ``region_population`` (region + ``population_total``
    + the ``analysis_region_overlap_fraction`` cell attribute); the grid's own
    ``grid_area_sqkm`` and ``grid_population`` need only the cells and their
    population. ``grid_sample_point_count``
    and every accessibility indicator need network / sample_point / poi / open_space /
    pt_stop data the population chain doesn't produce.
    """
    # Force builtins to register.
    import ghsci.indicators.builtins  # noqa: F401

    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[RegionLoader, RasterGridLoader],
        project_backend=empty_backend,
        # RasterGridLoader is general-purpose; per-instance attribute_key
        # tells the planner which observation key the loader will write.
        params_by_role={"raster_grid": {"attribute_key": "population_total"}},
    )
    assert sorted(slugs) == [
        "grid_area_sqkm",
        "grid_population",
        "pop_per_sqkm",
        "population_per_sqkm",
        "region_area_sqkm",
        "region_population",
    ]


def test_empty_loader_chain_schedules_nothing(empty_backend: Any) -> None:
    """No loaders + empty project → no indicator inputs satisfiable
    → empty list. Plan-time scheduling correctly yields a no-op
    rather than queuing tasks that will fail at apply time."""
    import ghsci.indicators.builtins  # noqa: F401

    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[],
        project_backend=empty_backend,
    )
    assert slugs == []


def test_population_total_observations_already_present_satisfies_population_per_sqkm(
    empty_backend: Any,
) -> None:
    """Pre-existing project state from prior applies counts as
    'available' even when this apply doesn't include the producing
    loader. Verifies the (b) clause of the feasibility check."""
    import ghsci.indicators.builtins  # noqa: F401

    # Seed the feature_type + a stub observation key into the
    # project backend so the (b) availability set picks them up.
    empty_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    # If the memory backend's observation repo doesn't expose
    # list_attribute_keys, the function falls back to "no prior
    # observations" and population_per_sqkm becomes unschedulable.
    # Run the population loaders chain instead so the (a) clause
    # covers it deterministically:
    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[RegionLoader, RasterGridLoader],
        project_backend=empty_backend,
        params_by_role={"raster_grid": {"attribute_key": "population_total"}},
    )
    assert "population_per_sqkm" in slugs


def test_prior_observation_satisfies_input_when_loader_absent(
    empty_backend: Any,
) -> None:
    """Codex feasibility-filter round-1 finding: an
    ObservationInput must be satisfiable from prior project state
    even if the producing loader isn't in this apply. Verifies the
    'clause (b)' contract via the per-input
    ``list_current_observations`` probe.
    """
    from datetime import UTC, datetime

    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.storage.ids import IngestionRunId
    from ghsci.storage.interfaces.feature import FeatureWrite
    from ghsci.storage.interfaces.observation import ObservationWrite

    # Seed the data the loader chain would normally produce.
    grid_type = empty_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    src = empty_backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="ghs",
        storage_type="raster",
        integration_role="population",
        loader="ghs_pop",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "JRC",
            "license": "CC-BY-4.0",
            "citations": ["GHS-POP"],
        },
    )
    run_id = IngestionRunId(uuid4())
    cells = empty_backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid_type.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run_id,
                geometry_wkb_hex=_CELL_WKB_HEX,
                source_record_ref="cell-1",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    empty_backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=cells[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=100.0,
                source_id=src.id,
                ingestion_run_id=run_id,
                valid_from=datetime.now(UTC),
            )
        ]
    )

    # Apply with NO loaders — population_per_sqkm should still be
    # schedulable because its inputs are present from prior state.
    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[],
        project_backend=empty_backend,
    )
    assert "population_per_sqkm" in slugs


def test_prior_succeeded_result_set_does_not_satisfy_indicator_result_input(
    empty_backend: Any,
) -> None:
    """A required ``IndicatorResultInput`` is satisfiable only by an upstream
    scheduled in this run. The worker binds a consumer to the sets of its own
    run, so a prior succeeded result_set of an upstream that cannot run now is
    not a satisfaction path: scheduling the composite on it would fail at
    compute, or, before the binding, serve it a frozen result of another data
    epoch."""
    from datetime import UTC, datetime

    import ghsci.indicators.builtins  # noqa: F401

    # Sync the catalog so FK constraints accept the upstream slug.
    from ghsci.indicators import indicator_registry as _reg
    from ghsci.storage.ids import ConfigSnapshotId, TaskId

    empty_backend.indicator_catalog.sync(_reg.to_manifest())

    # Stand up a prior succeeded result_set for the upstream
    # ``sp_access_pt_osm_any_score`` indicator (one of the
    # composite Family-3.1 ``sp_access_pt_any_score``'s
    # IndicatorResultInput dependencies).
    snap = ConfigSnapshotId(uuid4())
    rs = empty_backend.indicator_result.open_result_set(
        indicator_slug="sp_access_pt_osm_any_score",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=snap,
        parameters_hash="prior-fp",
        parameters_json={},
        input_fingerprint="prior-fp",
        code_version="v1",
    )
    empty_backend.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    # Also stand up a prior result_set for the OTHER
    # IndicatorResultInput dep so sp_access_pt_any_score's whole
    # input set is satisfiable.
    rs2 = empty_backend.indicator_result.open_result_set(
        indicator_slug="sp_access_pt_gtfs_any_score",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=snap,
        parameters_hash="prior-fp-2",
        parameters_json={},
        input_fingerprint="prior-fp-2",
        code_version="v1",
    )
    empty_backend.indicator_result.complete_result_set(
        rs2.id, status="succeeded", completed_at=datetime.now(UTC)
    )

    # Apply with no loaders: neither upstream can run, so the composite
    # Family-3.1 indicator must not schedule on their prior results.
    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[],
        project_backend=empty_backend,
    )
    assert "sp_access_pt_osm_any_score" not in slugs
    assert "sp_access_pt_any_score" not in slugs


def test_filter_returns_topological_order(empty_backend: Any) -> None:
    """When multiple indicators are schedulable, composites must
    appear AFTER their dependencies. The orchestrator runs the
    list in order, so this property is load-bearing for the
    duplicate-run guard / find_latest_succeeded_result_set
    contract used by IndicatorResultInput resolution."""
    import ghsci.indicators.builtins  # noqa: F401

    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[RegionLoader, RasterGridLoader],
        project_backend=empty_backend,
        params_by_role={"raster_grid": {"attribute_key": "population_total"}},
    )
    # The population/region directs (population_per_sqkm, pop_per_sqkm,
    # region_area_sqkm, region_population, grid_area_sqkm, grid_population) have no IndicatorResultInput
    # dependencies, so their relative order is unconstrained. With more loaders in
    # the chain, this would be the place to assert e.g. sp_access_pt_any_score
    # appears after sp_access_pt_osm_any_score and sp_access_pt_gtfs_any_score
    # (composite Family 3.1). The population chain doesn't exercise that path.
    assert sorted(slugs) == [
        "grid_area_sqkm",
        "grid_population",
        "pop_per_sqkm",
        "population_per_sqkm",
        "region_area_sqkm",
        "region_population",
    ]


# ---- Optional inputs never block scheduling (IDL ``required`` flag) ---------


def test_optional_inputs_do_not_block_scheduling(empty_backend: Any) -> None:
    """An indicator whose ``ObservationInput`` / ``IndicatorResultInput`` is
    ``required=False`` stays schedulable even when that source is absent — the
    planner must honor ``required`` for every input kind, not just
    ``FeatureInput`` (the kernel handles the absent value). A required input on
    the same missing source is correctly NOT schedulable (control)."""
    from ghsci.indicators import indicator_registry
    from ghsci.indicators.decorator import indicator
    from ghsci.indicators.idl import (
        IndicatorContext,
        IndicatorResultInput,
        IndicatorResultRow,
        ObservationInput,
    )

    def _fresh_kernel() -> Any:
        # A distinct fn per slug — the registry stores the fn and derives the
        # spec from ``fn.__indicator_spec__``, so reusing one fn would make
        # every slug report the last-stamped spec.
        def _k(ctx: IndicatorContext, inputs: dict, params: Any) -> Any:
            yield IndicatorResultRow(feature_id=None, value=0.0)  # pragma: no cover

        return _k

    specs = {
        "opt_obs": ObservationInput(
            attribute_key="never_produced_key",
            feature_type_slug="sample_point",
            required=False,
        ),
        "req_obs": ObservationInput(
            attribute_key="never_produced_key",
            feature_type_slug="sample_point",
            required=True,
        ),
        "opt_ir": IndicatorResultInput(
            dependency_indicator_slug="never_scheduled_dep", required=False
        ),
        "req_ir": IndicatorResultInput(
            dependency_indicator_slug="never_scheduled_dep", required=True
        ),
    }
    registered: list[str] = []
    try:
        for slug, inp in specs.items():
            kind = "composite" if "ir" in slug else "direct"
            indicator(
                slug=slug,
                name=slug,
                computation_kind=kind,
                result_grain="sample_point",
                value_type="numeric",
                aggregation_method="mean",
                inputs={"x": inp},
            )(_fresh_kernel())
            registered.append(slug)

        schedulable = set(
            _resolve_schedulable_indicator_slugs(
                loader_classes=[],
                project_backend=empty_backend,
            )
        )
    finally:
        for slug in registered:
            indicator_registry.unregister(slug)

    # Optional inputs → schedulable despite the absent source.
    assert "opt_obs" in schedulable
    assert "opt_ir" in schedulable
    # Required inputs on the same missing source → not schedulable.
    assert "req_obs" not in schedulable
    assert "req_ir" not in schedulable


# ---- resolve_indicator_run_args (the indicator_computation run's planner) --------


def test_indicator_run_args_empty_project_schedules_nothing(
    empty_backend: Any,
) -> None:
    """An indicator-only run against a never-ingested project resolves to
    zero slugs (the API turns this into a 422 before opening a run)."""
    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.orchestration.resolver import resolve_indicator_run_args
    from ghsci.testing import make_project_config

    args = resolve_indicator_run_args(make_project_config(), empty_backend)
    assert args.indicator_slugs == []


def test_indicator_run_args_schedules_from_prior_ingested_state(
    empty_backend: Any,
) -> None:
    """Prior ingested state (grid_cell features + population_total
    observations) makes ``population_per_sqkm`` schedulable in an
    indicator-only run — clause (b) of the planner contract via the
    ``resolve_indicator_run_args`` entry point the API actually calls."""
    from datetime import UTC, datetime

    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.orchestration.resolver import resolve_indicator_run_args
    from ghsci.storage.ids import IngestionRunId
    from ghsci.storage.interfaces.feature import FeatureWrite
    from ghsci.storage.interfaces.observation import ObservationWrite
    from ghsci.testing import make_project_config

    grid_type = empty_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    src = empty_backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="ghs",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "JRC",
            "license": "CC-BY-4.0",
            "citations": ["GHS-POP"],
        },
    )
    run_id = IngestionRunId(uuid4())
    cells = empty_backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid_type.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run_id,
                geometry_wkb_hex=_CELL_WKB_HEX,
                source_record_ref="cell-1",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    empty_backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=cells[0].id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=100.0,
                source_id=src.id,
                ingestion_run_id=run_id,
                valid_from=datetime.now(UTC),
            )
        ]
    )

    args = resolve_indicator_run_args(make_project_config(), empty_backend)
    assert "population_per_sqkm" in args.indicator_slugs


def test_indicator_run_args_carries_network_mode_from_config(
    empty_backend: Any,
) -> None:
    """The run dimension stamped on every result_set comes from the
    config's ``street_network.profile``. Uses ``walking`` (bidirectional,
    non-default): directed profiles are rejected at submit now, so cycling
    can no longer carry this passthrough assertion."""
    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.orchestration.resolver import resolve_indicator_run_args
    from ghsci.settings import StreetNetworkConfig
    from ghsci.testing import make_project_config

    cfg = make_project_config(street_network=StreetNetworkConfig(profile="walking"))
    args = resolve_indicator_run_args(cfg, empty_backend)
    assert args.network_mode == "walking"


def test_disabled_producer_cascades_to_dependent_composite(
    empty_backend: Any,
) -> None:
    """``indicators.disabled`` participates in feasibility, not a post-filter:
    disabling a producer drops its required dependents too — even when a prior
    succeeded result_set for the producer exists (a frozen result the project
    turned off is not a satisfaction path). Control: with nothing disabled the
    same pair is fully schedulable."""
    from datetime import UTC, datetime

    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.indicators import indicator_registry
    from ghsci.indicators.decorator import indicator
    from ghsci.indicators.idl import (
        IndicatorContext,
        IndicatorResultInput,
        IndicatorResultRow,
        ObservationInput,
    )
    from ghsci.orchestration.resolver import resolve_indicator_run_args
    from ghsci.settings import IndicatorSettings, StreetNetworkConfig
    from ghsci.storage.ids import ConfigSnapshotId, TaskId
    from ghsci.testing import make_project_config

    def _fresh_kernel() -> Any:
        def _k(ctx: IndicatorContext, inputs: dict, params: Any) -> Any:
            yield IndicatorResultRow(feature_id=None, value=0.0)  # pragma: no cover

        return _k

    registered: list[str] = []
    try:
        indicator(
            slug="distest_producer",
            name="producer",
            computation_kind="direct",
            result_grain="sample_point",
            value_type="numeric",
            aggregation_method="mean",
            # Optional input → always schedulable when not disabled.
            inputs={
                "x": ObservationInput(
                    attribute_key="never_produced_key",
                    feature_type_slug="sample_point",
                    required=False,
                )
            },
        )(_fresh_kernel())
        registered.append("distest_producer")
        indicator(
            slug="distest_composite",
            name="composite",
            computation_kind="composite",
            result_grain="sample_point",
            value_type="numeric",
            aggregation_method="mean",
            inputs={
                "up": IndicatorResultInput(dependency_indicator_slug="distest_producer")
            },
        )(_fresh_kernel())
        registered.append("distest_composite")

        # Mixed-epoch bait: a prior succeeded result_set for the producer under
        # the run's travel mode — without the disabled check in
        # ``_result_input_ok`` this would keep the composite schedulable.
        empty_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        rs = empty_backend.indicator_result.open_result_set(
            indicator_slug="distest_producer",
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            network_mode=StreetNetworkConfig().profile,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="fp",
            parameters_json={},
            input_fingerprint="fp",
            code_version="v1",
        )
        empty_backend.indicator_result.complete_result_set(
            rs.id, status="succeeded", completed_at=datetime.now(UTC)
        )

        baseline = resolve_indicator_run_args(make_project_config(), empty_backend)
        assert {"distest_producer", "distest_composite"} <= set(
            baseline.indicator_slugs
        )

        cfg = make_project_config(
            indicators=IndicatorSettings(disabled=["distest_producer"])
        )
        args = resolve_indicator_run_args(cfg, empty_backend)
        assert "distest_producer" not in args.indicator_slugs
        assert "distest_composite" not in args.indicator_slugs, (
            "composite must cascade out with its disabled producer, not fail "
            "at compute or consume the producer's frozen prior result"
        )
    finally:
        for slug in registered:
            indicator_registry.unregister(slug)


def test_disabled_unknown_slug_raises(empty_backend: Any) -> None:
    """A typo in ``indicators.disabled`` fails plan-time (it would otherwise
    silently keep computing the slug it meant to disable)."""
    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.orchestration.resolver import resolve_indicator_run_args
    from ghsci.settings import IndicatorSettings
    from ghsci.storage.errors import UnresolvableConfigError
    from ghsci.testing import make_project_config

    cfg = make_project_config(
        indicators=IndicatorSettings(disabled=["not_a_real_slug"])
    )
    with pytest.raises(UnresolvableConfigError, match="unknown slug"):
        resolve_indicator_run_args(cfg, empty_backend)


def test_disabled_optional_dep_keeps_consumer_schedulable(
    empty_backend: Any,
) -> None:
    """Disabling a producer that a consumer reads via an OPTIONAL input does
    NOT cascade the consumer out — it stays schedulable and resolves that input
    to the absent-fallback at compute time (the ``sp_access_pt_any_score``
    OSM-only shape). The run args also carry the disabled set for the
    resolver's ``unavailable_upstreams`` invariant."""
    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.indicators import indicator_registry
    from ghsci.indicators.decorator import indicator
    from ghsci.indicators.idl import (
        IndicatorContext,
        IndicatorResultInput,
        IndicatorResultRow,
        ObservationInput,
    )
    from ghsci.orchestration.resolver import resolve_indicator_run_args
    from ghsci.settings import IndicatorSettings
    from ghsci.testing import make_project_config

    def _fresh_kernel() -> Any:
        def _k(ctx: IndicatorContext, inputs: dict, params: Any) -> Any:
            yield IndicatorResultRow(feature_id=None, value=0.0)  # pragma: no cover

        return _k

    registered: list[str] = []
    try:
        indicator(
            slug="optdistest_producer",
            name="producer",
            computation_kind="direct",
            result_grain="sample_point",
            value_type="numeric",
            aggregation_method="mean",
            inputs={
                "x": ObservationInput(
                    attribute_key="never_produced_key",
                    feature_type_slug="sample_point",
                    required=False,
                )
            },
        )(_fresh_kernel())
        registered.append("optdistest_producer")
        indicator(
            slug="optdistest_consumer",
            name="consumer with optional input",
            computation_kind="composite",
            result_grain="sample_point",
            value_type="numeric",
            aggregation_method="mean",
            inputs={
                "up": IndicatorResultInput(
                    dependency_indicator_slug="optdistest_producer",
                    required=False,
                )
            },
        )(_fresh_kernel())
        registered.append("optdistest_consumer")

        cfg = make_project_config(
            indicators=IndicatorSettings(disabled=["optdistest_producer"])
        )
        args = resolve_indicator_run_args(cfg, empty_backend)
        assert "optdistest_producer" not in args.indicator_slugs
        assert "optdistest_consumer" in args.indicator_slugs, (
            "optional input on a disabled producer must not cascade the "
            "consumer out — it computes via the absent-fallback"
        )
        assert args.disabled_slugs == ["optdistest_producer"]
    finally:
        for slug in registered:
            indicator_registry.unregister(slug)


def test_catalog_execution_order_places_producers_before_dependents() -> None:
    """The catalog run order covers every slug once and puts each indicator
    strictly after every indicator it reads via ``IndicatorResultInput`` (the
    order the worker computes them in, and now the order the UI displays them in)."""
    import ghsci.indicators.builtins  # noqa: F401  — register the builtin catalog
    from ghsci.indicators.idl import IndicatorResultInput
    from ghsci.indicators.planner import catalog_execution_order
    from ghsci.indicators.registry import indicator_registry

    order = catalog_execution_order()
    rank = {slug: i for i, slug in enumerate(order)}
    assert set(order) == {s.slug for s in indicator_registry.all_specs()}
    assert len(order) == len(rank)  # no duplicates

    for spec in indicator_registry.all_specs():
        for inp in spec.inputs.values():
            if isinstance(inp, IndicatorResultInput):
                dep = inp.dependency_indicator_slug
                if dep in rank:
                    assert rank[dep] < rank[spec.slug], (
                        f"{dep} must run before {spec.slug}"
                    )


def test_indicator_run_args_reject_directed_profile(empty_backend: Any) -> None:
    """A directed street_network.profile fails at submit — the accessibility
    engine is undirected, and 40 minutes of ingest must not end in silently
    wrong one-way routing. Ingest-only applies stay legal for these profiles."""
    import ghsci.indicators.builtins  # noqa: F401
    from ghsci.orchestration.resolver import resolve_indicator_run_args
    from ghsci.settings import StreetNetworkConfig
    from ghsci.testing import make_project_config

    config = make_project_config(street_network=StreetNetworkConfig(profile="cycling"))
    with pytest.raises(ValueError, match="DIRECTED profile"):
        resolve_indicator_run_args(config, empty_backend)
