"""Tier 5 — the Las Palmas reference project's every value, with and without the routing layout.

The searches run on a renumbered routing graph (``_reach_layout``, reverse
Cuthill-McKee) and map back to the graph's own numbering at their boundary. No
value may move for it, under any methodology. Here the bundled reference project
(every input pinned; green space and urban heat, which read public services, find
nothing here and download nothing) is prepared and computed with the searches in the graph's own numbering, which is how they ran before the layout,
then its indicators are computed again on the layout, in the same project so the
features are the same rows. Every value of every indicator, sample points
included, must have the same bits, the same flag and the same lineage.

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
from ghsci.loaders._download import DownloadHTTPError
from ghsci.settings.deployment import DeploymentConfig
from ghsci.settings.examples import las_palmas_2025_reference_template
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
    every catalogue, Earth Engine's too (the template's green method), finds no scene,
    the climate is a fixed one, the zone map has no zone and WorldPop has no file for
    the country: neither loader downloads anything."""
    monkeypatch.setattr("ghsci.imagery.sentinel2.search", lambda *_: [])
    monkeypatch.setattr("ghsci.imagery.green_ee.scene_ids", lambda *_: [])
    monkeypatch.setattr("ghsci.imagery.landsat.search", lambda *_: [])
    monkeypatch.setattr(
        "ghsci.imagery.chelsa.monthly_tasmax",
        lambda region: [20.0] * 5 + [30.0] * 4 + [20.0] * 3,
    )

    def no_zone(lattice: Any, out: Path) -> None:
        with rasterio.open(out, "w", **lattice.profile(1, "uint8", 0)) as zones:
            zones.write(np.zeros(lattice.shape, np.uint8), 1)

    def not_published(url: str, dest: Path, *, timeout_s: float) -> None:
        raise DownloadHTTPError("no such file", status_code=404)

    monkeypatch.setattr("ghsci.imagery.lcz.clip", no_zone)
    monkeypatch.setattr(
        "ghsci.loaders.builtins._age_structure._download_worldpop_member",
        not_published,
    )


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
    monkeypatch.setenv("GHSCI_PERSIST_SAMPLE_GRAIN", "1")  # sample points too
    config = las_palmas_2025_reference_template(codename="lp-layout-parity")
    body = config.model_copy(update={"methodology": methodology}).model_dump(
        mode="json", by_alias=True
    )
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
