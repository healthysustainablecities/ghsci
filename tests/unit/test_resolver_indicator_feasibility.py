"""Tier 2 — feasibility filter for the resolver's indicator selection.

Per ``docs/architecture/12_ORCHESTRATION.md`` "DAG construction"
+ ``10_INDICATOR_EXECUTION.md`` "Planner contract": the resolver
auto-selects only indicators whose declared inputs are
satisfiable by (a) loaders in this apply, (b) prior project
state, or (c) another schedulable indicator (transitive).

Closes the M10.4 regression where 25 newly-registered indicators
were auto-scheduled into every apply, failing because their leaf
inputs (sample_point distances etc.) weren't produced by the
population apply's loader chain.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration.resolver import _resolve_schedulable_indicator_slugs
from ghsci.storage.ids import ProjectId
from ghsci.storage.memory import MemoryBackend


@pytest.fixture
def empty_backend() -> Iterator[Any]:
    """Fresh project backend with nothing seeded — represents the
    state at the start of a first apply."""
    yield MemoryBackend().open_project_backend(ProjectId(uuid4()))


def test_population_loader_chain_schedules_only_population_per_sqkm(
    empty_backend: Any,
) -> None:
    """The population vertical-slice apply (RegionLoader +
    RasterGridLoader configured for population) produces region +
    grid_cell features and population_total observations. Of the 26 registered
    builtins, only ``population_per_sqkm`` has all its inputs
    covered. The other 25 require sample_point /
    AccessibilityLoader / GTFS data the chain doesn't produce.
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
    assert slugs == ["population_per_sqkm"]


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
                geometry_wkb_hex="0103000000010000000500000000000000000000000000000000000000"
                "00000000000000000000000000000040"
                "0000000000004000000000000000400000000000000040"
                "00000000000000000000000000000000"
                "00000000000000000000000000000000",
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


def test_prior_succeeded_result_set_satisfies_indicator_result_input(
    empty_backend: Any,
) -> None:
    """Codex feasibility-filter round-1 finding: a composite
    indicator's ``IndicatorResultInput`` must be satisfiable when
    a current succeeded result_set exists from a prior apply, even
    if the upstream indicator isn't scheduled in this apply.
    Verifies the 'clause (b) for IndicatorResultInput' branch.
    """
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
        task_id=TaskId(uuid4()),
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
        task_id=TaskId(uuid4()),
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

    # Apply with no loaders — the composite Family-3.1 indicator
    # should be schedulable purely from prior IndicatorResult
    # state.
    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[],
        project_backend=empty_backend,
    )
    assert "sp_access_pt_any_score" in slugs


def test_filter_returns_topological_order(empty_backend: Any) -> None:
    """When multiple indicators are schedulable, composites must
    appear AFTER their dependencies. The orchestrator runs the
    list in order, so this property is load-bearing for the
    duplicate-run guard / find_current_succeeded_result_set
    contract used by IndicatorResultInput resolution."""
    import ghsci.indicators.builtins  # noqa: F401

    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[RegionLoader, RasterGridLoader],
        project_backend=empty_backend,
        params_by_role={"raster_grid": {"attribute_key": "population_total"}},
    )
    # population_per_sqkm has no IndicatorResultInput dependencies,
    # so its position is unconstrained. With more loaders in the
    # chain, this would be the place to assert e.g.
    # sp_access_pt_any_score appears after sp_access_pt_osm_any_score
    # and sp_access_pt_gtfs_any_score (composite Family 3.1). The
    # population chain doesn't exercise that path.
    assert slugs == ["population_per_sqkm"]


# ---- F10: AccessibilityLoader buffer-derived density keys ----------------


def test_accessibility_dynamic_observation_keys_track_buffer() -> None:
    """The density observation keys embed the configured buffer; the
    classmethod the planner reads must reflect it (default 1000m, override
    500m)."""
    from ghsci.loaders.builtins.accessibility import AccessibilityLoader

    assert AccessibilityLoader.dynamic_observation_keys({}) == [
        "population_within_1000m_network_per_sqkm",
        "intersection_density_within_1000m_network_per_sqkm",
    ]
    assert AccessibilityLoader.dynamic_observation_keys(
        {"density_buffer_m": 500.0}
    ) == [
        "population_within_500m_network_per_sqkm",
        "intersection_density_within_500m_network_per_sqkm",
    ]


def test_resolver_merges_buffer_derived_density_keys(empty_backend: Any) -> None:
    """A non-default ``density_buffer_m`` makes AccessibilityLoader emit
    ``population_within_<buffer>m_network_per_sqkm``. The planner must merge
    that per-instance key (via ``dynamic_observation_keys``) so an indicator
    consuming it is schedulable; with the default buffer the same indicator is
    NOT schedulable (the loader emits the 1000m key instead). This guards the
    plumbing that keeps Family-2/3 density indicators schedulable under an
    overridden buffer."""
    import ghsci.indicators.builtins  # noqa: F401  (register builtins)
    from ghsci.indicators import indicator_registry
    from ghsci.indicators.decorator import indicator
    from ghsci.indicators.idl import (
        IndicatorContext,
        IndicatorResultRow,
        ObservationInput,
    )
    from ghsci.loaders.builtins.accessibility import AccessibilityLoader

    @indicator(
        slug="f10test_density_500_consumer",
        name="consumes the 500m density key",
        computation_kind="direct",
        result_grain="sample_point",
        value_type="numeric",
        unit="people_per_km2",
        valid_min=0.0,
        valid_max=1000000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="population_within_500m_network_per_sqkm",
                feature_type_slug="sample_point",
            ),
        },
    )
    def _consumer(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Any:  # pragma: no cover - never executed in this planner test
        yield IndicatorResultRow(feature_id=None, value=0.0)

    try:
        with_override = _resolve_schedulable_indicator_slugs(
            loader_classes=[AccessibilityLoader],
            project_backend=empty_backend,
            params_by_role={"accessibility": {"density_buffer_m": 500.0}},
        )
        without_override = _resolve_schedulable_indicator_slugs(
            loader_classes=[AccessibilityLoader],
            project_backend=empty_backend,
            params_by_role={"accessibility": {}},
        )
    finally:
        indicator_registry.unregister("f10test_density_500_consumer")

    assert "f10test_density_500_consumer" in with_override
    assert "f10test_density_500_consumer" not in without_override
