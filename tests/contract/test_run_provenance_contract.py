"""Tier 3 — the record of a data preparation, read from both editions, and what it
keeps in the download store (``workflow.provenance``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely

from ghsci._hashing import canonical_json, sha256_file
from ghsci.cache.artifacts import ArtifactCache
from ghsci.cache.maintenance import enforce_shared_cache_budget
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.storage.ids import RunId
from ghsci.storage.interfaces.workflow import PhaseOutputRow, PhaseRunRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.provenance import (
    data_preparation_provenance,
    outputs_computed_from,
)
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
    NOW,
    _phase,
    _workflow,
    markers,
    plane,
    project,
    publisher,
)

__all__ = ["markers", "plane", "project", "publisher"]

pytestmark = pytest.mark.contract


def _a_phase(phase_run_id: Any, *, created_at: datetime | None = None) -> PhaseRunRow:
    return PhaseRunRow(
        id=str(phase_run_id),
        workflow_run_id=str(uuid4()),
        phase_key=DATA,
        phase_version=1,
        position=0,
        status="succeeded",
        created_at=created_at or datetime.now(UTC) - timedelta(hours=1),
    )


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
            store, phase=_a_phase(phase_run_id), pins_for=lambda role: []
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


def test_a_later_run_records_the_file_it_read_and_a_reused_one_its_own_tools(
    backend_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file is registered once, by the first run that read its path: a later run of
    the same path still lists it, by the bytes there now. A run reused by a later
    phase keeps the tool versions of the phase that made it."""
    raster = tmp_path / "population.tif"
    raster.write_bytes(b"first")
    tools = {"gdal": "1"}
    monkeypatch.setattr(
        "ghsci.workflow.provenance.software_versions", lambda: dict(tools)
    )
    with open_backend(backend_kind, tmp_path / "backend") as backend:
        opened = open_project(backend)
        store = opened.backend
        source = register_source(store, slot="population", role="population")

        def ingest(phase_run_id: RunId, key: str) -> Any:
            run = store.ingestion_run.start_ingestion_run(
                source_id=source,
                orchestrator="loader_runner",
                phase_run_id=phase_run_id,
                transformation_step="derive",
                code_version="v1",
                idempotency_key=key,
                source_content_sha256=None,
                parameters_json={"source_path": str(raster)},
                config_snapshot_id=opened.snapshot_id,
            )
            store.file_asset.register_file_asset(
                source_id=source,
                ingestion_run_id=run.id,
                zone="raw",
                storage_uri=str(raster),
                format="geotiff",
                sha256=sha256_file(raster),
                size_bytes=raster.stat().st_size,
                metadata_json={"original_name": raster.name},
            )
            store.ingestion_run.complete_ingestion_run(
                run.id, status="succeeded", completed_at=datetime.now(UTC)
            )
            return run

        def record(phase: PhaseRunRow, earlier: Any = None) -> dict[str, Any]:
            return data_preparation_provenance(
                store, phase=phase, pins_for=lambda role: [], earlier=earlier
            )

        ingest(RunId(uuid4()), "first settings")
        raster.write_bytes(b"other")
        second = RunId(uuid4())
        run = ingest(second, "other settings")
        made = record(_a_phase(second))
        (entry,) = made["inputs"]
        (file,) = entry["files"]
        assert (file["name"], file["sha256"]) == (raster.name, sha256_file(raster))
        assert made["software"][entry["software"]]["gdal"] == "1"

        tools["gdal"] = "2"
        third = RunId(uuid4())
        store.ingestion_run.record_reuse(run.id, phase_run_id=third)
        reused = _a_phase(third, created_at=datetime.now(UTC))
        (entry,) = (again := record(reused, made))["inputs"]
        assert again["software"][entry["software"]]["gdal"] == "1"
        assert entry["files"] == [file]
        # made before records were kept: not known, and not guessed
        assert record(reused)["inputs"][0]["software"] is None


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


def test_results_are_linked_to_the_data_they_were_computed_from(
    plane: SqliteControlPlane, publisher: Any, project: str
) -> None:
    """Not to the newest: another run may have prepared the data again since."""
    outputs = plane.phase_output
    first = _publish(plane, publisher, project, DATA)
    old_results = _publish(plane, publisher, project, INDICATORS, upstream=first)
    publisher._now = lambda: NOW + timedelta(hours=2)
    second = _publish(plane, publisher, project, DATA)

    def source_of(started: datetime, generation: str | None = None) -> str | None:
        phase = _a_phase(uuid4()).model_copy(update={"started_at": started})
        output = outputs_computed_from(
            outputs, project, phase=phase, generation_id=generation or phase.id
        )
        return None if output is None else output.id

    # Started before the data were prepared again, published after.
    assert source_of(NOW + timedelta(hours=1)) == first.id
    assert source_of(NOW + timedelta(hours=3)) == second.id
    # Failed in part: what is served is still the earlier run's.
    assert source_of(NOW + timedelta(hours=3), old_results.phase_run_id) == first.id
    # Results of a run that published no output, or none at all.
    assert source_of(NOW + timedelta(hours=3), str(uuid4())) is None
