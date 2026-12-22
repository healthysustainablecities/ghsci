"""Tier 3 — the record of a data preparation, read from both editions, and what it
keeps in the download store (``workflow.provenance``)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely

from ghsci._hashing import canonical_json
from ghsci.cache.artifacts import ArtifactCache
from ghsci.cache.maintenance import enforce_shared_cache_budget
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.storage.ids import RunId
from ghsci.storage.interfaces.workflow import PhaseOutputRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.provenance import data_preparation_provenance
from tests._support.backends import open_backend, open_project
from tests._support.feature_seed import (
    POLY_WKB_HEX,
    feature_write,
    register_source,
    register_type,
)
from tests.contract.test_phase_publication_contract import (
    DATA,
    INDICATORS,
    _phase,
    _workflow,
    markers,
    plane,
    project,
    publisher,
)

__all__ = ["markers", "plane", "project", "publisher"]

pytestmark = pytest.mark.contract


@pytest.mark.parametrize("kind", ["place", "geojson"])
def test_the_study_area_is_recorded_by_its_shape(
    backend_kind: str, tmp_path: Path, kind: str
) -> None:
    """One hash in both editions, and the whole shape only where nothing else holds
    it: a place name may be drawn differently the next time it is looked up."""
    phase_run_id = RunId(uuid4())
    long_text = "x" * 100_000
    with open_backend(backend_kind, tmp_path / "backend") as backend:
        opened = open_project(backend)
        store = opened.backend
        source = register_source(store, slot="region", role="region")
        run = store.ingestion_run.start_ingestion_run(
            source_id=source,
            orchestrator="loader_runner",
            phase_run_id=phase_run_id,
            transformation_step="region",
            code_version="v1",
            idempotency_key="k",
            source_content_sha256=None,
            parameters_json={"kind": kind, "wkt": long_text},
            config_snapshot_id=opened.snapshot_id,
        )
        store.feature.bulk_insert_features(
            [
                feature_write(
                    ftype_id=register_type(store, slug="region"),
                    slug="region",
                    src_id=source,
                    ref=REGION_SOURCE_RECORD_REF,
                    run_id=run.id,
                )
            ]
        )
        store.ingestion_run.complete_ingestion_run(
            run.id, status="succeeded", completed_at=datetime.now(UTC)
        )
        record = data_preparation_provenance(
            store, phase_run_id=phase_run_id, pins_for=lambda role: []
        )

    (entry,) = record["inputs"]
    assert entry["role"] == "region"
    assert entry["parameters"]["wkt"]["length"] == len(long_text)
    assert long_text not in canonical_json(record)
    boundary = record["boundary"]
    shape = shapely.from_wkb(bytes.fromhex(POLY_WKB_HEX))
    assert boundary["sha256"] == (
        "e21f3bcf94b15070e3d4557c3b1961e6b1545864420ba1ac805268a42b9cda0b"
    )
    if kind == "place":
        assert shapely.from_wkb(bytes.fromhex(boundary["wkb_hex"])).equals(shape)
    else:
        assert "wkb_hex" not in boundary


def _publish(
    plane: SqliteControlPlane,
    publisher: Any,
    project: str,
    key: str,
    *,
    content_sha256: str | None = None,
    upstream: PhaseOutputRow | None = None,
) -> PhaseOutputRow:
    workflow = _workflow(plane, project)
    phase = _phase(plane, workflow.id, key)
    source = {"": {"content_sha256": content_sha256}}
    output: PhaseOutputRow = publisher.publish(
        phase,
        project_id=project,
        scenario_id=None,
        scenario_key="",
        input_fingerprint=phase.id,
        upstream_output_ids=[upstream.id] if upstream else None,
        artifact_manifest={"files": [], "provenance": {"inputs": [{"sources": source}]}}
        if key == DATA
        else None,
    )
    plane.workflow.set_workflow_status(workflow.id, status="succeeded")
    return output


def test_the_files_behind_the_results_on_show_outlive_their_pins(
    plane: SqliteControlPlane, publisher: Any, project: str, tmp_path: Path
) -> None:
    """No pin names the file at all here, as after an update whose run failed. It is
    held while the published results come from it, and released when they do not."""
    cache = ArtifactCache(tmp_path / "global.sqlite")
    root = tmp_path / "cache"

    def build(staging: Path) -> None:
        (staging / "city.osm.pbf").write_bytes(b"the extract of the day")

    try:
        kept = cache.get_or_build(
            root / "osm" / ("e" * 64),
            ["city.osm.pbf"],
            build,
            artifact_key="e" * 64,
            artifact_kind="osm_source_pbf",
            producer="test",
            producer_version="1",
        )
    finally:
        cache.close()

    def survives() -> bool:
        enforce_shared_cache_budget(root, plane.cache_catalog, max_bytes=0)
        return plane.cache_catalog.get_artifact("e" * 64) is not None

    old = _publish(
        plane, publisher, project, DATA, content_sha256=kept.members[0].content_sha256
    )
    _publish(plane, publisher, project, INDICATORS, upstream=old)
    assert survives()

    # Prepared again from newer data; the indicators on show are still the old ones.
    new = _publish(plane, publisher, project, DATA, content_sha256="b" * 64)
    assert survives()

    _publish(plane, publisher, project, INDICATORS, upstream=new)
    assert not survives()
