"""Tier 5 — the Las Palmas reference project's every value, with and without the routing layout.

The searches run on a renumbered routing graph (``_reach_layout``, reverse
Cuthill-McKee) and map back to the graph's own numbering at their boundary. No
value may move for it, under any methodology. Here the bundled reference project
(every input pinned; green space and urban heat, which read public services, find
nothing here and download nothing) is prepared and computed with the searches in the graph's own numbering, which is how they ran before the layout,
then its indicators are computed again on the layout, in the same project so the
features are the same rows. Every value of every indicator must have the same
bits, the same flag and the same lineage; a sample point's, read from the
snapshot's per-point file, the same bits.

The network built for the project names itself by a digest that is part of every
cache's identity; it must also be the one the row-by-row digest gives.

Each methodology runs the whole project twice: minutes and about 2 GB apiece.
A push that reaches the computation runs the default methodology's (``pipeline``,
scripts/ci_changes.py); the other two are ``slow`` as well, so they run nightly,
not three at once beside every other job's tests on the shared CI host.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient

import ghsci.indicators._input_fingerprint as input_fingerprint
import ghsci.indicators.builtins._accessibility_core as core
from ghsci.settings.deployment import DeploymentConfig
from ghsci.settings.examples import las_palmas_2025_reference_template
from ghsci.settings.urban_heat import UrbanHeatConfig
from tests._support.legacy_heat_offline import offline
from tests._support.workflow_http import (
    seed_draft,
    start_workflow,
    wait_for_workflow,
)
from tests.unit.test_network_digests import (
    _row_by_row_legacy,
    _row_by_row_semantic,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.pipeline,
    # The global five minutes is for hangs; this waits up to 30 for each run
    # (_run), and on a loaded host one run alone can pass five.
    pytest.mark.timeout(1800),
]


@pytest.fixture(autouse=True)
def _no_remote_imagery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Green space and urban heat run for every project and read public services. Here
    green's catalogues, Earth Engine's too (the template's green method), find no
    scene, and heat runs its open route on constants
    (``tests._support.legacy_heat_offline``): nothing is downloaded."""
    monkeypatch.setattr("ghsci.imagery.sentinel2.search", lambda *_: [])
    monkeypatch.setattr("ghsci.imagery.green_ee.scene_ids", lambda *_: [])
    offline(monkeypatch)


@contextmanager
def _client(data: Path) -> Iterator[TestClient]:
    from ghsci.api.app import create_app_from_deployment

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {"data_dir": str(data), "uploads_dir": str(data / "uploads")},
            "cache": {"dir": str(data / "cache")},
            # In process, so the search numbering patched below is the one used.
            "executor": {
                "apply_in_subprocess": False,
                "worker_memory_limit_bytes": 0,
                "worker_scratch_limit_bytes": 0,
            },
            "lineage": {"transport": "file", "file_path": str(data / "lineage")},
            "reporting": {"basemap": None},
        }
    )
    with TestClient(create_app_from_deployment(deployment)) as client:
        yield client


def _run(data: Path, project: str, body: dict[str, Any] | None) -> None:
    """Prepare and compute the project from ``body``, or, without one, compute
    its indicators again."""
    with _client(data) as client:
        if body is not None:
            seed_draft(client, project, body)
            status, created = start_workflow(client, project)
        else:
            status, created = start_workflow(
                client,
                project,
                scope="phase_only",
                start_phase="indicator_computation",
                target_phase="indicator_computation",
                recompute_policy="always",
            )
        assert status == 202, created
        state = wait_for_workflow(
            client, created["workflow_run_id"], timeout_s=1800.0, poll_interval_s=1.0
        )
        assert state["status"] == "succeeded", state


def _grid_results(con: Any, data: Path) -> list[tuple[Any, ...]]:
    """The results on the grid, read from their files, as rows of the same shape."""
    squares = con.execute(
        "SELECT source_record_ref, CAST(attributes_json ->> '$.row' AS INTEGER), "
        "CAST(attributes_json ->> '$.col' AS INTEGER) FROM curated.feature "
        "WHERE type_slug = 'grid_cell' AND is_current"
    ).fetchall()
    top, left = min(s[1] for s in squares), min(s[2] for s in squares)
    rows: list[tuple[Any, ...]] = []
    for slug, mode, digest, completed_at in con.execute(
        "SELECT indicator_slug, network_mode, grid_layer_digest, completed_at "
        "FROM curated.indicator_result_set "
        "WHERE grid_layer_digest IS NOT NULL AND scenario_id IS NULL"
    ).fetchall():
        (file,) = data.rglob(f"grid/{digest}.tif")
        with rasterio.open(file) as src:
            value, state = src.read()
        for ref, row, col in squares:
            number, flag = value[row - top, col - left], state[row - top, col - left]
            if flag:
                numeric = None if np.isnan(number) else float(number)
                rows.append(
                    (slug, mode, "grid_cell", ref, completed_at, "numeric", numeric)
                    + (None, None, None, float(flag), None, None)
                )
    return rows


def _sample_point_results(con: Any, data: Path) -> list[tuple[Any, ...]]:
    """The per-point values, read from the generation snapshot's file, as rows
    of the same shape (the time is their result set's)."""
    import pyarrow.parquet as pq

    (file,) = data.rglob("snapshots/*/sample_point_results.parquet")
    refs = dict(
        con.execute(
            "SELECT CAST(id AS VARCHAR), source_record_ref FROM curated.feature "
            "WHERE type_slug = 'sample_point' AND is_current"
        ).fetchall()
    )
    sets = {
        set_id: (mode, completed_at)
        for set_id, mode, completed_at in con.execute(
            "SELECT CAST(id AS VARCHAR), network_mode, completed_at "
            "FROM curated.indicator_result_set"
        ).fetchall()
    }
    table = pq.read_table(file)
    metadata = {k.decode(): v.decode() for k, v in table.schema.metadata.items()}
    ids = table.column("feature_id").to_pylist()
    rows: list[tuple[Any, ...]] = []
    for slug in (c for c in table.column_names if c in metadata):
        mode, completed_at = sets[metadata[slug]]
        for feature_id, number in zip(ids, table.column(slug).to_pylist(), strict=True):
            rows.append(
                (slug, mode, "sample_point", refs[feature_id], completed_at, "numeric")
                + (number, None, None, None, None, None, None)
            )
    return rows


def _results(data: Path) -> tuple[dict[tuple[Any, ...], tuple[Any, ...]], Any]:
    """Every current value, keyed by (indicator, mode, feature type, record ref),
    as raw bits; and the network sentinel's attributes."""
    import duckdb  # noqa: TID251 - reads the file a finished run left, not domain code

    (db,) = (data / "projects").glob("*/project.duckdb")
    con = duckdb.connect(str(db), read_only=True)
    try:
        con.execute("LOAD spatial")
        rows = con.execute(
            """
            SELECT rs.indicator_slug, rs.network_mode, f.type_slug,
                   f.source_record_ref, r.computed_at, r.value_type, r.value_numeric,
                   r.value_text, CAST(r.value_json AS TEXT), r.unit, r.quality_flag,
                   r.confidence, CAST(r.lineage_json AS TEXT)
            FROM curated.indicator_result r
            JOIN curated.indicator_result_set rs ON rs.id = r.result_set_id
            JOIN curated.feature f ON f.id = r.feature_id
            WHERE r.status = 'ok' AND rs.scenario_id IS NULL
            """
        ).fetchall()
        rows += _grid_results(con, data)
        rows += _sample_point_results(con, data)
        (network,) = con.execute(
            "SELECT CAST(attributes_json AS TEXT) FROM curated.feature "
            "WHERE type_slug = 'network'"
        ).fetchall()
    finally:
        con.close()
    values: dict[tuple[Any, ...], tuple[Any, ...]] = {}
    for slug, mode, ftype, ref, computed_at, *value in rows:
        number = value[1]
        value[1] = None if number is None else struct.pack("!d", number)
        assert (slug, mode, ftype, ref) not in values
        values[(slug, mode, ftype, ref)] = (computed_at, *value)
    return values, json.loads(network[0])


@pytest.mark.parametrize(
    "methodology",
    [
        "legacy_v0",  # the default
        pytest.param("legacy_v4_16", marks=pytest.mark.slow),
        pytest.param("v1", marks=pytest.mark.slow),
    ],
)
def test_every_value_is_the_same_on_the_routing_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, methodology: str
) -> None:
    config = las_palmas_2025_reference_template(codename="lp-layout-parity")
    body = config.model_copy(
        update={
            "methodology": methodology,
            "urban_heat": UrbanHeatConfig(method="legacy_open"),
        }
    ).model_dump(mode="json", by_alias=True)
    data = tmp_path / "data"
    project = str(uuid4())

    with monkeypatch.context() as patch:
        # The searches in the graph's own numbering, as before the layout.
        patch.setattr(
            core,
            "_routing_order",
            lambda indptr, indices, *, symmetric: np.arange(
                indptr.size - 1, dtype=np.int32
            ),
        )
        _run(data, project, body)
    own, network = _results(data)
    # As after a deploy of new code: every indicator's code identity moves, so
    # none is reused and every one is computed again.
    code_version = input_fingerprint.indicator_code_version
    monkeypatch.setattr(
        input_fingerprint,
        "indicator_code_version",
        lambda spec: code_version(spec) + "\0routing-layout",
    )
    _run(data, project, None)
    layout, _ = _results(data)

    assert set(layout) == set(own)
    assert len({key[0] for key in own}) >= 60, "the project computed little"
    assert sum(key[2] == "sample_point" for key in own) > 100_000
    changed = [key for key, value in layout.items() if value[1:] != own[key][1:]]
    assert not changed, f"{len(changed)} values moved, e.g. {changed[:5]}"
    # Computed again, not reused.
    assert min(value[0] for value in layout.values()) > max(
        value[0] for value in own.values()
    )

    nodes = gpd.read_parquet(network["nodes_path"])
    edges = gpd.read_parquet(network["edges_path"])
    if "semantic_legacy_network_sha256" in network:
        assert network["semantic_legacy_network_sha256"] == _row_by_row_legacy(
            nodes, edges
        )
    else:
        assert network["semantic_network_sha256"] == _row_by_row_semantic(nodes, edges)
