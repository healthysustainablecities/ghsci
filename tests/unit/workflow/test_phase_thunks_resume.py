"""Tier 2 — relaunch reconstructs the plan from durable rows (ADR D5).

The indicator planner probes *prior project state*, which an interrupted
attempt itself already changed — so a relaunch that replans from scratch
produces a different DAG and the plan-immutability guard rejects it. The fix
re-derives the slug set from the stored rows and lets the deterministic task
identity reproduce the exact stored DAG.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ghsci.settings import (
    CountryReference,
    CRSReference,
    RegionFromPlace,
)
from ghsci.testing import make_population_source, make_project_config
from ghsci.workflow.phase_thunks import (
    PhaseAlreadyFailedError,
    StoredPlanDriftError,
    _assert_resumable,
    _stored_indicator_args,
)

pytestmark = pytest.mark.unit


def _config():  # noqa: ANN202
    return make_project_config(
        name="Sydney",
        codename="sydney",
        region=RegionFromPlace(query="Sydney, Australia"),
        metric_crs=CRSReference(id="EPSG:7856"),
        country=CountryReference(code="AU"),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )


def _task(node_ref: str, *, kind: str = "indicator_compute", **kw: object) -> object:
    defaults = {"task_key": node_ref, "required": True, "status": "pending"}
    defaults.update(kw)
    return SimpleNamespace(node_ref=node_ref, task_kind=kind, **defaults)


def test_stored_slugs_come_back_in_catalog_order() -> None:
    from ghsci.indicators.planner import catalog_execution_order

    ordered = catalog_execution_order()
    picked = [ordered[2], ordered[0]]  # deliberately out of order
    args = _stored_indicator_args(_config(), [_task(s) for s in reversed(picked)])

    assert args.indicator_slugs == [s for s in ordered if s in set(picked)]
    assert args.network_mode == _config().street_network.profile
    # Slugs without an override run on spec defaults and are absent here.
    assert set(args.params_by_slug) <= set(picked)


def test_a_stored_slug_this_build_lacks_is_drift_not_a_merge() -> None:
    with pytest.raises(StoredPlanDriftError, match="ghost_indicator"):
        _stored_indicator_args(_config(), [_task("ghost_indicator")])


def test_loader_rows_do_not_leak_into_the_indicator_plan() -> None:
    from ghsci.indicators.planner import catalog_execution_order

    slug = catalog_execution_order()[0]
    args = _stored_indicator_args(
        _config(),
        [_task("osm.region.derive", kind="loader_step"), _task(slug)],
    )
    assert args.indicator_slugs == [slug]


def test_a_terminally_failed_required_task_fails_the_relaunch_fast() -> None:
    with pytest.raises(PhaseAlreadyFailedError, match="region"):
        _assert_resumable(
            [
                _task("region", kind="loader_step", status="failed"),
                _task("grid", kind="loader_step", status="succeeded"),
            ]
        )


def test_failed_optional_tasks_do_not_block_a_relaunch() -> None:
    _assert_resumable(
        [
            _task("region", kind="loader_step", status="succeeded"),
            _task("walkability", status="failed", required=False),
        ]
    )


def test_retryable_states_do_not_block_a_relaunch() -> None:
    _assert_resumable(
        [
            _task("region", kind="loader_step", status="ready"),
            _task("grid", kind="loader_step", status="waiting_retry"),
        ]
    )


def test_missing_draft_is_a_typed_error_not_a_validation_crash() -> None:
    from uuid import uuid4

    from ghsci.storage.ids import ProjectId
    from ghsci.storage.interfaces.project_config import UnknownProjectError
    from ghsci.workflow.phase_thunks import _config_for

    project_id = ProjectId(uuid4())
    plane = SimpleNamespace(project_config=SimpleNamespace(get_draft=lambda _pid: None))
    workflow = SimpleNamespace(config_snapshot_id=None)
    with pytest.raises(UnknownProjectError, match=str(project_id)):
        _config_for(plane, workflow, project_id)  # type: ignore[arg-type]
