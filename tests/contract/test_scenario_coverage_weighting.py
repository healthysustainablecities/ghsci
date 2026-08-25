"""Tier 3 — scenarios and the effective population weight.

The effective weight is ``population_total x analysis_region_overlap_fraction``, and
both factors are resolved **live** at compute time rather than materialised at ingest.
That is not a performance choice, it is the reason scenarios work at all: a
coverage-adjusted population observation written once at ingest would go stale the
moment a scenario overrode the population or swapped a cell, and would quietly oblige
scenario authors to maintain a second derived row by hand.

Delta model, for the record: ``feature_add`` / ``feature_remove`` /
``observation_override`` / ``observation_remove`` / ``relationship_add`` /
``relationship_remove``. **There is no geometry-override delta**, so a scenario cannot
reshape an existing cell, and nothing here pretends it can.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.wkb
from shapely.geometry import box

from ghsci.indicators._weights import ANALYSIS_REGION_OVERLAP_ATTRIBUTE
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.scenarios import GridCellScenarioService
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    RunId,
    ScenarioDeltaId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.storage.interfaces.scenario import ScenarioDelta
from tests._support.backends import open_backend, open_project

_NOW = datetime.now(UTC)
_OVERLAP = ANALYSIS_REGION_OVERLAP_ATTRIBUTE
# The analysis region for every test here: the unit square.
_REGION = box(0.0, 0.0, 1.0, 1.0)


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _hex(geom: Any) -> str:
    return shapely.wkb.dumps(geom).hex().upper()


def _seed(pb: Any) -> dict[str, Any]:
    """An analysis region plus one fully-inside grid cell with 100 people."""
    region_ft = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    cell_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    src = pb.source_catalog.register_or_get_source(
        slot_name="population",
        provider="synthetic",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "s",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    run = pb.ingestion_run.start_ingestion_run(
        source_id=src.id,
        orchestrator="test",
        phase_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"scn_{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    [region] = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ft.id,
                type_slug="region",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_hex(_REGION),
                source_record_ref=REGION_SOURCE_RECORD_REF,
                valid_from=_NOW,
            )
        ]
    )
    [cell] = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=cell_ft.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_hex(box(0.2, 0.2, 0.4, 0.4)),
                source_record_ref="px_0_0",
                attributes_json={_OVERLAP: 1.0, "area_km2": 1.0},
                valid_from=_NOW,
            )
        ]
    )
    pb.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=cell.id,
                source_id=src.id,
                ingestion_run_id=run.id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=100.0,
                unit="people",
                valid_from=_NOW,
            )
        ]
    )
    scenario_id = pb.scenario.create_scenario(
        # The fixture's project: scenario.project_id is a foreign key under a
        # shared schema, so "a project" has to be one that exists.
        project_id=pb.contract_project_id,
        name="s",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    return {
        "region": region,
        "cell": cell,
        "cell_ft": cell_ft,
        "src": src,
        "run": run,
        "scenario_id": scenario_id,
    }


def _overlaps(pb: Any, scenario_id: Any) -> dict[Any, float | None]:
    return pb.feature.list_current_feature_attribute(
        feature_type_slug="grid_cell",
        attribute_key=_OVERLAP,
        scenario_id=scenario_id,
    )


def _population(pb: Any, scenario_id: Any) -> dict[Any, float | None]:
    return {
        o.feature_id: o.value_numeric
        for o in pb.observation.list_current_observations(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
            scenario_id=scenario_id,
        )
    }


# ---- the two factors both respond to the overlay ----------------------


@pytest.mark.contract
def test_observation_override_moves_the_effective_weight(project_backend: Any) -> None:
    """A scenario that rehouses people changes the weight, with no derived row to
    maintain — the population factor is read live."""
    pb = project_backend
    s = _seed(pb)
    pb.scenario.add_delta(
        s["scenario_id"],
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=s["scenario_id"],
            delta_kind="observation_override",
            target_feature_type_slug="grid_cell",
            target_feature_id=s["cell"].id,
            target_attribute_key="population_total",
            payload_json={"value_type": "numeric", "value_numeric": 250.0},
            created_at=_NOW,
        ),
    )
    assert _population(pb, None)[s["cell"].id] == 100.0
    assert _population(pb, s["scenario_id"])[s["cell"].id] == 250.0
    # The coverage factor is untouched: the cell did not move.
    assert _overlaps(pb, s["scenario_id"])[s["cell"].id] == 1.0


@pytest.mark.contract
def test_feature_remove_takes_the_cell_and_its_coverage_away(
    project_backend: Any,
) -> None:
    pb = project_backend
    s = _seed(pb)
    pb.scenario.add_delta(
        s["scenario_id"],
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=s["scenario_id"],
            delta_kind="feature_remove",
            target_feature_type_slug="grid_cell",
            target_feature_id=s["cell"].id,
            payload_json={},
            created_at=_NOW,
        ),
    )
    assert s["cell"].id in _overlaps(pb, None)
    assert s["cell"].id not in _overlaps(pb, s["scenario_id"])


# ---- feature_add: the fraction is derived, never taken on trust --------


@pytest.mark.contract
def test_added_grid_cell_gets_its_overlap_derived_from_geometry(
    project_backend: Any,
) -> None:
    """A scenario-added cell that omits its coverage fraction still gets a correct one.

    Left to itself, ``feature_add`` carries whatever ``attributes_json`` the caller put
    in it — and a cell with no fraction would make every regional aggregate raise. The
    grid-cell service derives it from the geometry instead."""
    pb = project_backend
    s = _seed(pb)
    service = GridCellScenarioService(pb)
    # A cell 40 % inside the region's eastern edge.
    added_id = service.add_grid_cell(
        scenario_id=s["scenario_id"],
        payload={
            "feature_type_id": str(s["cell_ft"].id),
            "type_slug": "grid_cell",
            "source_id": str(s["src"].id),
            "ingestion_run_id": str(s["run"].id),
            "geometry_wkb_hex": _hex(box(0.9, 0.2, 1.1, 0.4)),
            "source_record_ref": "scenario_cell_1",
        },
    )
    overlaps = _overlaps(pb, s["scenario_id"])
    assert added_id in overlaps
    assert overlaps[added_id] == pytest.approx(0.5, rel=1e-3)


@pytest.mark.contract
def test_added_grid_cell_gets_its_containment_edge_atomically(
    project_backend: Any,
) -> None:
    """The cell and its edge go in together. A cell with no edge is invisible to every
    regional aggregate, so a half-written pair is not a smaller version of this change
    — it is a different, wrong one."""
    pb = project_backend
    s = _seed(pb)
    added_id = GridCellScenarioService(pb).add_grid_cell(
        scenario_id=s["scenario_id"],
        payload={
            "feature_type_id": str(s["cell_ft"].id),
            "type_slug": "grid_cell",
            "source_id": str(s["src"].id),
            "ingestion_run_id": str(s["run"].id),
            "geometry_wkb_hex": _hex(box(0.5, 0.5, 0.6, 0.6)),
            "source_record_ref": "scenario_cell_2",
        },
    )
    edges = pb.feature_relationship.list_relationships_by_kind(
        relationship_kind="spatial_containment",
        child_type_slug="grid_cell",
        scenario_id=s["scenario_id"],
    )
    children = {e.child_feature_id for e in edges}
    assert added_id in children
    parents = {e.parent_feature_id for e in edges if e.child_feature_id == added_id}
    assert parents == {s["region"].id}


@pytest.mark.contract
def test_added_grid_cell_rejects_a_fraction_that_disagrees_with_geometry(
    project_backend: Any,
) -> None:
    """A supplied fraction is checked against the geometry, never trusted.

    The fraction weights the cell's people in every regional aggregate. A caller who
    claimed 1.0 for a cell half outside would silently move the city's population."""
    pb = project_backend
    s = _seed(pb)
    with pytest.raises(PreconditionFailedError, match="disagrees with the geometry"):
        GridCellScenarioService(pb).add_grid_cell(
            scenario_id=s["scenario_id"],
            payload={
                "feature_type_id": str(s["cell_ft"].id),
                "type_slug": "grid_cell",
                "source_id": str(s["src"].id),
                "ingestion_run_id": str(s["run"].id),
                "geometry_wkb_hex": _hex(box(0.9, 0.2, 1.1, 0.4)),  # really 50 % in
                "source_record_ref": "scenario_cell_3",
                "attributes_json": {_OVERLAP: 1.0},  # claims it is fully inside
            },
        )


@pytest.mark.contract
def test_added_grid_cell_accepts_a_fraction_that_agrees(project_backend: Any) -> None:
    """Supplying the *right* fraction is fine — the service validates, it does not
    forbid."""
    pb = project_backend
    s = _seed(pb)
    added_id = GridCellScenarioService(pb).add_grid_cell(
        scenario_id=s["scenario_id"],
        payload={
            "feature_type_id": str(s["cell_ft"].id),
            "type_slug": "grid_cell",
            "source_id": str(s["src"].id),
            "ingestion_run_id": str(s["run"].id),
            "geometry_wkb_hex": _hex(box(0.2, 0.2, 0.3, 0.3)),
            "source_record_ref": "scenario_cell_4",
            "attributes_json": {_OVERLAP: 1.0},
        },
    )
    assert _overlaps(pb, s["scenario_id"])[added_id] == pytest.approx(1.0)


# ---- the repository read keeps missing distinct from zero -------------


@pytest.mark.contract
def test_missing_attribute_reads_as_none_not_zero(project_backend: Any) -> None:
    """A cell with no coverage fraction reads as ``None``, never ``0.0``.

    They mean opposite things: ``0.0`` is a cell legitimately outside the region and
    weighing nothing; ``None`` is a cell whose share nobody knows. The first is a
    weight, the second is an error — and collapsing them would silently erase the
    cell instead of complaining about it."""
    pb = project_backend
    s = _seed(pb)
    [bare] = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                id=FeatureId(uuid4()),
                feature_type_id=s["cell_ft"].id,
                type_slug="grid_cell",
                source_id=s["src"].id,
                ingestion_run_id=s["run"].id,
                geometry_wkb_hex=_hex(box(5.0, 5.0, 5.1, 5.1)),
                source_record_ref="no_attrs",
                attributes_json={},  # no fraction at all
                valid_from=_NOW,
            )
        ]
    )
    [zeroed] = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                id=FeatureId(uuid4()),
                feature_type_id=s["cell_ft"].id,
                type_slug="grid_cell",
                source_id=s["src"].id,
                ingestion_run_id=s["run"].id,
                geometry_wkb_hex=_hex(box(6.0, 6.0, 6.1, 6.1)),
                source_record_ref="zero_overlap",
                attributes_json={_OVERLAP: 0.0},  # genuinely outside
                valid_from=_NOW,
            )
        ]
    )
    overlaps = _overlaps(pb, None)
    assert overlaps[bare.id] is None
    assert overlaps[zeroed.id] == 0.0


# ---- atomicity: a failing SECOND insert must roll back the first -------


@pytest.mark.contract
def test_add_deltas_rolls_back_a_committed_first_insert(project_backend: Any) -> None:
    """The failure must occur DURING the second INSERT, not in pre-validation.

    A delta rejected by the up-front checks never reaches the database, so "nothing was
    written" would prove nothing about rollback. Here both deltas pass validation and
    the first genuinely executes; the second carries the *same primary key* and so
    violates it mid-transaction. If the writes were not one unit — as they were not,
    when the service looped over ``add_delta`` — the first would survive, leaving a
    scenario-added cell with no containment edge: present in the grid, invisible to
    every regional aggregate.
    """
    pb = project_backend
    s = _seed(pb)
    duplicate_id = ScenarioDeltaId(uuid4())

    def _delta(kind: str) -> ScenarioDelta:
        return ScenarioDelta(
            id=duplicate_id,  # SAME id on both -> the 2nd INSERT trips the PK
            scenario_id=s["scenario_id"],
            delta_kind=kind,  # type: ignore[arg-type]
            target_feature_type_slug="grid_cell",
            target_feature_id=s["cell"].id,
            payload_json={},
            created_at=_NOW,
        )

    before = len(pb.scenario.list_deltas(s["scenario_id"]))
    with pytest.raises(Exception):  # noqa: B017 - DuckDB constraint error
        pb.scenario.add_deltas(
            s["scenario_id"], [_delta("feature_add"), _delta("feature_remove")]
        )

    after = pb.scenario.list_deltas(s["scenario_id"])
    assert len(after) == before, (
        "the first insert executed and must have been rolled back; "
        f"found {len(after) - before} surviving delta(s)"
    )
    assert not [d for d in after if d.id == duplicate_id]


@pytest.mark.contract
def test_add_deltas_is_all_or_nothing_on_the_happy_path(project_backend: Any) -> None:
    """Both deltas land together."""
    pb = project_backend
    s = _seed(pb)
    before = len(pb.scenario.list_deltas(s["scenario_id"]))
    pb.scenario.add_deltas(
        s["scenario_id"],
        [
            ScenarioDelta(
                id=ScenarioDeltaId(uuid4()),
                scenario_id=s["scenario_id"],
                delta_kind="feature_remove",
                target_feature_type_slug="grid_cell",
                target_feature_id=s["cell"].id,
                payload_json={},
                created_at=_NOW,
            ),
            ScenarioDelta(
                id=ScenarioDeltaId(uuid4()),
                scenario_id=s["scenario_id"],
                delta_kind="relationship_remove",
                target_feature_type_slug="grid_cell",
                target_feature_id=s["cell"].id,
                payload_json={
                    "parent_feature_id": str(s["region"].id),
                    "child_feature_id": str(s["cell"].id),
                    "relationship_kind": "spatial_containment",
                },
                created_at=_NOW,
            ),
        ],
    )
    assert len(pb.scenario.list_deltas(s["scenario_id"])) == before + 2
