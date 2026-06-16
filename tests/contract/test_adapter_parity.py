"""Tier 3 — memory/duckdb adapter parity for FeatureRelationship.

The single riskiest piece of the storage layer is the transitive-closure
maintenance, implemented in parallel in the memory and duckdb adapters. The
existing ``test_feature_relationship_contract`` asserts each backend against a
hand-written expected set (parametrized) — but that cannot catch a divergence
where the two adapters disagree on a detail the hand-written assertion didn't
probe (extra leaked rows, depth/path-filtering edge cases, read ordering).

This net runs an *identical* relationship write sequence through BOTH adapters
and asserts they produce byte-identical normalized reads (and identical
raise outcomes). It is the regression guard for the planned closure-table
elimination (P1-03'): the recompute-on-read replacement must reproduce exactly
what these scenarios capture against today's materialized closure.

Per the remediation plan: GREEN here on the un-refactored code is the contract;
any RED is a real pre-existing memory/duckdb divergence to fix on its own.

Scope note: this net asserts agreement only where both adapters are *contracted*
to agree — reads after successful writes, and the raise outcome on invalid
writes. It deliberately does NOT assert mid-batch rollback parity: the memory
backend is documented non-transactional (it mutates dicts; see
``src/ghsci/storage/memory/__init__.py`` "Transactional asymmetry"), so a batch
that raises *after* a valid edge leaves a partial state in memory by design.
DuckDB's all-or-nothing rollback for that case is guarded separately and
duckdb-specifically by
``test_atomicity_contract.test_relationship_write_rolls_back_closure_on_cycle_in_batch``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import CycleDetectedError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    IndicatorResultSetId,
    IngestionRunId,
    TaskId,
)
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.relationship_fixtures import (
    Edge,
    Reseed,
    Scenario,
    Write,
    open_duckdb_backend,
    open_memory_backend,
    run_scenario,
    seed_group,
)

# One containment kind unless noted; proximity scenarios set metric/distance.
SCENARIOS: list[Scenario] = [
    # 1 — single edge.
    Scenario(
        id="single_edge",
        features=(("a", "grid_cell"), ("b", "grid_cell")),
        steps=(Write((Edge("a", "b"),)),),
    ),
    # 2 — two-step chain written in ONE batch (intra-batch a->b then b->c:
    #     forces the duckdb slow per-edge closure path).
    Scenario(
        id="intra_batch_two_step",
        features=(("a", "grid_cell"), ("b", "grid_cell"), ("c", "grid_cell")),
        steps=(Write((Edge("a", "b"), Edge("b", "c"))),),
    ),
    # 3 — three-step chain across SEPARATE batches (incremental closure growth).
    Scenario(
        id="three_step_separate_batches",
        features=(
            ("a", "grid_cell"),
            ("b", "grid_cell"),
            ("c", "grid_cell"),
            ("d", "grid_cell"),
        ),
        steps=(
            Write((Edge("a", "b"),)),
            Write((Edge("b", "c"),)),
            Write((Edge("c", "d"),)),
        ),
    ),
    # 4 — diamond cross-product: a reaches d via two paths (closure case 4).
    Scenario(
        id="diamond_cross_product",
        features=(
            ("a", "grid_cell"),
            ("b", "grid_cell"),
            ("c", "grid_cell"),
            ("d", "grid_cell"),
        ),
        steps=(
            Write((Edge("a", "b"), Edge("a", "c"), Edge("b", "d"), Edge("c", "d"))),
        ),
    ),
    # 5 — re-parent retirement cascade: X->B replaces A->B; A loses B and C.
    Scenario(
        id="reparent_retirement_cascade",
        features=(
            ("a", "grid_cell"),
            ("b", "grid_cell"),
            ("c", "grid_cell"),
            ("x", "grid_cell"),
        ),
        steps=(
            Write((Edge("a", "b"), Edge("b", "c"))),
            Write((Edge("x", "b"),)),
        ),
    ),
    # 6 — idempotent re-apply: writing the same chain twice changes nothing.
    Scenario(
        id="idempotent_reapply",
        features=(("a", "grid_cell"), ("b", "grid_cell"), ("c", "grid_cell")),
        steps=(
            Write((Edge("a", "b"), Edge("b", "c"))),
            Write((Edge("a", "b"), Edge("b", "c"))),
        ),
    ),
    # 7 — self-loop rejected.
    Scenario(
        id="self_loop_rejected",
        features=(("a", "grid_cell"),),
        steps=(Write((Edge("a", "a"),), raises=CycleDetectedError),),
    ),
    # 8 — cycle across batches rejected (single-edge batch → trivial rollback).
    Scenario(
        id="cycle_across_batches_rejected",
        features=(("a", "grid_cell"), ("b", "grid_cell")),
        steps=(
            Write((Edge("a", "b"),)),
            Write((Edge("b", "a"),), raises=CycleDetectedError),
        ),
    ),
    # 9 — orphaning re-apply: endpoint-validity sweep retires dangling rows.
    Scenario(
        id="orphaning_endpoint_sweep",
        features=(("r", "region"), ("g1", "grid_cell"), ("g2", "grid_cell")),
        steps=(
            Write((Edge("r", "g1"), Edge("r", "g2"))),
            Reseed("grid_cell", ("gk",)),  # retires g1, g2
            Write((Edge("r", "gk"),)),
        ),
    ),
    # 10 — deep intra-batch dependency a->b->c->d in ONE batch (chained slow path).
    Scenario(
        id="intra_batch_deep_chain",
        features=(
            ("a", "grid_cell"),
            ("b", "grid_cell"),
            ("c", "grid_cell"),
            ("d", "grid_cell"),
        ),
        steps=(Write((Edge("a", "b"), Edge("b", "c"), Edge("c", "d"))),),
    ),
    # 11 — proximity: non-transitive, many-to-many, no closure rows.
    Scenario(
        id="proximity_no_closure",
        features=(("a", "grid_cell"), ("b", "grid_cell"), ("c", "grid_cell")),
        steps=(
            Write(
                (
                    Edge(
                        "a",
                        "b",
                        kind="euclidean_proximity",
                        metric="euclidean",
                        distance_m=120.0,
                    ),
                    Edge(
                        "a",
                        "c",
                        kind="euclidean_proximity",
                        metric="euclidean",
                        distance_m=200.0,
                    ),
                )
            ),
        ),
    ),
]


@pytest.mark.contract
@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.id for s in SCENARIOS])
def test_relationship_adapter_parity(scenario: Scenario, tmp_path: Path) -> None:
    """Memory and duckdb must agree on raise outcomes AND every normalized read
    for the same relationship write sequence."""
    with (
        open_memory_backend() as mem,
        open_duckdb_backend(tmp_path) as duck,
    ):
        mem_raised, mem_probes = run_scenario(mem, scenario)
        duck_raised, duck_probes = run_scenario(duck, scenario)

    assert mem_raised == duck_raised, (
        f"{scenario.id}: raise outcomes diverge — memory={mem_raised} duckdb={duck_raised}"
    )

    # Compare probe-by-probe for a readable first diff rather than one giant dict.
    assert mem_probes.keys() == duck_probes.keys(), (
        f"{scenario.id}: probed-read sets diverge"
    )
    for key in mem_probes:
        assert mem_probes[key] == duck_probes[key], (
            f"{scenario.id}: read {key} diverges — "
            f"memory={mem_probes[key]} duckdb={duck_probes[key]}"
        )


# --------------------------------------------------------------------------- #
# Observation adapter parity (P1-06) — per-(feature_id, attribute_key)         #
# retire-then-insert. The same write sequence through both backends must       #
# produce identical normalized reads.                                          #
# --------------------------------------------------------------------------- #


def _obs(
    feature_id: FeatureId,
    source_id: DataSourceId,
    run_id: IngestionRunId,
    *,
    attr: str,
    num: float | None = None,
    qf: str = "ok",
    unit: str | None = None,
) -> ObservationWrite:
    return ObservationWrite(
        feature_id=feature_id,
        source_id=source_id,
        ingestion_run_id=run_id,
        attribute_key=attr,
        value_type="numeric",
        value_numeric=num,
        quality_flag=qf,  # type: ignore[arg-type]
        unit=unit,
        valid_from=datetime.now(UTC),
    )


def _run_observation_parity(backend: Any) -> dict[tuple[Any, ...], Any]:
    (g1, g2, g3), _, gsrc, grun = seed_group(
        backend, ["g1", "g2", "g3"], type_slug="grid_cell"
    )
    (r,), _, rsrc, rrun = seed_group(backend, ["r"], type_slug="region")
    fid = {"g1": g1, "g2": g2, "g3": g3, "r": r}
    to_handle = {v: k for k, v in fid.items()}
    obs = backend.observation

    # batch 1: population on all three grid cells (incl. a 0.0).
    obs.bulk_upsert_current_observations(
        [
            _obs(g1, gsrc, grun, attr="population_total", num=10.0),
            _obs(g2, gsrc, grun, attr="population_total", num=20.0),
            _obs(g3, gsrc, grun, attr="population_total", num=0.0),
        ]
    )
    # batch 2: retire-then-insert g1 (15.0); a SECOND attr on g1; a NULL on g3.
    obs.bulk_upsert_current_observations(
        [
            _obs(g1, gsrc, grun, attr="population_total", num=15.0),
            _obs(g1, gsrc, grun, attr="area_sqkm", num=2.5, unit="km2"),
            _obs(g3, gsrc, grun, attr="population_total", qf="null"),
        ]
    )
    # batch 3: same attr on a DIFFERENT feature_type (region) — must not leak.
    obs.bulk_upsert_current_observations(
        [_obs(r, rsrc, rrun, attr="population_total", num=999.0)]
    )

    out: dict[tuple[Any, ...], Any] = {}
    for attr in ("population_total", "area_sqkm"):
        for slug in ("grid_cell", "region"):
            rows = obs.list_current_observations(
                attribute_key=attr, feature_type_slug=slug
            )
            out[("obs", attr, slug)] = sorted(
                (
                    to_handle[row.feature_id],
                    row.value_numeric,
                    row.quality_flag,
                    row.unit,
                    row.is_current,
                )
                for row in rows
            )
            vals = obs.list_current_values(
                attribute_key=attr, feature_type_slug=slug, include_nulls=True
            )
            out[("vals", attr, slug)] = sorted(
                (to_handle[k], v) for k, v in vals.items()
            )
    for h in ("g1", "g2", "g3", "r"):
        rows = obs.list_for_feature(fid[h])
        out[("forfeat", h)] = sorted(
            (row.attribute_key, row.value_numeric, row.quality_flag) for row in rows
        )
    return out


@pytest.mark.contract
def test_observation_adapter_parity(tmp_path: Path) -> None:
    with (
        open_memory_backend() as mem,
        open_duckdb_backend(tmp_path) as duck,
    ):
        m = _run_observation_parity(mem)
        d = _run_observation_parity(duck)
    assert m.keys() == d.keys()
    for key in m:
        assert m[key] == d[key], (
            f"observation read {key} diverges — memory={m[key]} duckdb={d[key]}"
        )


# --------------------------------------------------------------------------- #
# Indicator-result adapter parity (P1-06) — result-set lifecycle + reads +     #
# duplicate-run guard. Timestamps are fixed (not now()) so find_current_*      #
# ordering is deterministic across backends.                                   #
# --------------------------------------------------------------------------- #

_T1 = datetime(2026, 1, 1, tzinfo=UTC)
_T2 = datetime(2026, 1, 2, tzinfo=UTC)


def _result(
    rs_id: IndicatorResultSetId,
    feature_id: FeatureId,
    *,
    num: float | None = None,
    qf: str = "ok",
) -> IndicatorResultRow:
    return IndicatorResultRow(
        result_set_id=rs_id,
        feature_id=feature_id,
        value_type="numeric",
        value_numeric=num,
        quality_flag=qf,  # type: ignore[arg-type]
        computed_at=_T1,
    )


def _rs_norm(rs: Any) -> tuple[Any, ...] | None:
    if rs is None:
        return None
    return (rs.indicator_slug, rs.input_fingerprint, rs.status, rs.network_mode)


def _open(backend: Any, *, fp: str, csid: ConfigSnapshotId) -> Any:
    return backend.indicator_result.open_result_set(
        indicator_slug="density",
        task_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=csid,
        parameters_hash="ph",
        parameters_json={},
        input_fingerprint=fp,
        code_version="v1",
        network_mode=None,
    )


def _seed_density_indicator(backend: Any) -> None:
    """duckdb enforces indicator_result_set.indicator_slug → indicator_definition;
    register the slug so the FK is satisfied (memory has no such FK)."""
    backend.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug="density",
                    name="Density",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="ghsci.indicators:density",
                    result_grain="feature",
                    value_type="numeric",
                    synced_at=_T1,
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash="h-density",
        )
    )


def _run_indicator_result_parity(backend: Any) -> dict[tuple[Any, ...], Any]:
    _seed_density_indicator(backend)
    (g1, g2, g3), _, _, _ = seed_group(
        backend, ["g1", "g2", "g3"], type_slug="grid_cell"
    )
    to_handle = {g1: "g1", g2: "g2", g3: "g3"}
    ir = backend.indicator_result
    csid = ConfigSnapshotId(uuid4())

    # result_set 1 (fp1): rows incl. a NULL; complete at T1.
    rs1 = _open(backend, fp="fp1", csid=csid)
    ir.write_indicator_results(
        rs1.id,
        [
            _result(rs1.id, g1, num=1.5),
            _result(rs1.id, g2, num=2.5),
            _result(rs1.id, g3, qf="null"),
        ],
    )
    ir.complete_result_set(rs1.id, status="succeeded", completed_at=_T1)

    # result_set 2 (fp2): completes LATER (T2) → becomes the current succeeded.
    rs2 = _open(backend, fp="fp2", csid=csid)
    ir.write_indicator_results(rs2.id, [_result(rs2.id, g1, num=9.0)])
    ir.complete_result_set(rs2.id, status="succeeded", completed_at=_T2)

    out: dict[tuple[Any, ...], Any] = {}
    out[("list_results", "rs1")] = sorted(
        (to_handle[row.feature_id], row.value_numeric, row.quality_flag)
        for row in ir.list_results(rs1.id)
    )
    out[("values", "rs1")] = sorted(
        (to_handle[k], v)
        for k, v in ir.list_values_for_set(rs1.id, include_nulls=True).items()
    )
    out[("current_succeeded",)] = _rs_norm(
        ir.find_current_succeeded_result_set(indicator_slug="density", scenario_id=None)
    )
    out[("active", "fp1")] = _rs_norm(
        ir.find_active_result_set(
            indicator_slug="density", input_fingerprint="fp1", scenario_id=None
        )
    )
    out[("get", "rs1")] = _rs_norm(ir.get_result_set(rs1.id))

    # Duplicate-run guard: re-opening a (slug, fp, scenario, mode) with a live
    # succeeded set must raise the SAME error in both backends.
    try:
        _open(backend, fp="fp1", csid=csid)
        out[("dup_guard",)] = "<no-raise>"
    except Exception as exc:  # noqa: BLE001
        out[("dup_guard",)] = type(exc).__name__
    return out


@pytest.mark.contract
def test_indicator_result_adapter_parity(tmp_path: Path) -> None:
    with (
        open_memory_backend() as mem,
        open_duckdb_backend(tmp_path) as duck,
    ):
        m = _run_indicator_result_parity(mem)
        d = _run_indicator_result_parity(duck)
    assert m.keys() == d.keys()
    for key in m:
        assert m[key] == d[key], (
            f"indicator_result read {key} diverges — memory={m[key]} duckdb={d[key]}"
        )
