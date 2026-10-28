"""Tier 2 — publications stamped under the old phase fingerprints are re-stamped.

``compute_fingerprints`` moved from hand-picked config sections to the nodes'
settings identities. A publication whose stored digest the old formula
reproduces, over the snapshot it was built from, gets the new formula's digest
of that same snapshot, so a project that was up to date stays so after the
deploy. One the old formula does not reproduce keeps its digest.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.api.analysis_state import compute_fingerprints, legacy_fingerprints
from ghsci.api.fingerprint_backfill import restamp_legacy_fingerprints
from ghsci.settings import ProjectConfig
from ghsci.settings.aggregation import RegularGridAggregation
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRow,
    PhaseRunRow,
    WorkflowRunRow,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from ghsci.workflow.freshness import fingerprint_for

pytestmark = pytest.mark.unit

PROJECT_ID = ProjectId(UUID("22222222-2222-2222-2222-222222222222"))
NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
PHASES = ("data_preparation", "indicator_computation", "report_generation")


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[Any]:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    instance.project_config.save_draft(
        PROJECT_ID, name="LP", codename="lp", config={}, create_if_absent=True
    )
    yield instance
    instance.close()


def _built(plane: Any, config: ProjectConfig, stamps: dict[str, str]) -> None:
    """One workflow on ``config``'s snapshot publishing each phase with its stamp."""
    snapshot = plane.project_config.create_snapshot(
        PROJECT_ID, config, source="api", code_version="v1"
    )
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=str(PROJECT_ID),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="report_generation",
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="succeeded",
            config_snapshot_id=str(snapshot.id),
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="tester",
            code_version="v1",
            trace_context=None,
            created_at=NOW,
        )
    )
    for position, (key, stamp) in enumerate(stamps.items()):
        phase = PhaseRunRow(
            id=str(uuid4()),
            workflow_run_id=workflow.id,
            phase_key=key,
            phase_version=1,
            position=position,
            status="succeeded",
            desired_input_fingerprint=stamp,
            created_at=NOW,
        )
        plane.workflow.create_phases([phase])
        plane.phase_output.publish(
            PhaseOutputRow(
                id=str(uuid4()),
                project_id=str(PROJECT_ID),
                scenario_id=None,
                scenario_key="",
                phase_key=key,
                phase_version=1,
                generation=1,
                phase_run_id=phase.id,
                input_fingerprint=stamp,
                created_at=NOW,
            ),
            invalidates=[],
            now=NOW,
        )


def _stored(plane: Any, key: str) -> tuple[str, str]:
    """The pointer's digest and its output's, which must move together."""
    state = plane.phase_output.get_current(str(PROJECT_ID), "", key)
    output = plane.phase_output.get_output(state.current_output_id)
    return state.input_fingerprint, output.input_fingerprint


def test_a_build_the_old_formula_reproduces_gets_the_new_digest(plane: Any) -> None:
    config = make_project_config()
    old = legacy_fingerprints(config)
    _built(
        plane,
        config,
        {
            "data_preparation": fingerprint_for(old, "data_preparation") or "",
            "indicator_computation": fingerprint_for(old, "indicator_computation")
            or "",
            # Built on other settings: not this snapshot's digest under either formula.
            "report_generation": "built-on-other-settings",
        },
    )

    assert restamp_legacy_fingerprints(plane) == 2

    new = compute_fingerprints(config)
    for key in ("data_preparation", "indicator_computation"):
        assert _stored(plane, key) == (fingerprint_for(new, key),) * 2
    assert _stored(plane, "report_generation") == ("built-on-other-settings",) * 2
    assert restamp_legacy_fingerprints(plane) == 0, "a second pass changes nothing"


def test_a_build_from_before_a_population_revision_keeps_reading_as_one(
    plane: Any,
) -> None:
    """Stamped without the revision (the code had not reached it), it is re-stamped
    without it too, so it still differs from the draft only by the revision and
    reads as "the population data was updated", not as a settings change."""
    config = make_project_config().model_copy(
        update={"aggregation": RegularGridAggregation()}
    )
    without = legacy_fingerprints(config, population_revisions=False)
    assert without != legacy_fingerprints(config)
    _built(plane, config, {"data_preparation": without.map_layers or ""})

    assert restamp_legacy_fingerprints(plane) == 1

    restamped, _ = _stored(plane, "data_preparation")
    assert (
        restamped == compute_fingerprints(config, population_revisions=False).map_layers
    )
    assert restamped != compute_fingerprints(config).map_layers
