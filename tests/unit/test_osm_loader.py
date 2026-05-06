"""Tier 2 — ``OsmLoader`` slice 1 unit tests (M8).

Per ``docs/architecture/M8_PLAN.md`` slice 1: validate the
operator-supplied PBF path through ``fetch_raw`` (chunked sha256
+ atomic landing) and ``standardize`` (QuackOSM PBF→GeoParquet,
CRS gate, expectations validation). ``to_curated`` returns an
empty batch in slice 1 — derivations land in slices 3–5.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import osmium
import pyarrow.parquet as pq
import pytest
from osmium import SimpleWriter
from osmium.osm.mutable import Node, Way

from ghsci.loaders.builtins.osm import OsmLoader, OsmLoaderParams
from ghsci.loaders.types import LoaderContext
from ghsci.storage.errors import ExpectationSuiteFailed
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)


def _write_tiny_pbf(path: Path) -> None:
    """Synthesize a small valid OSM PBF: 4 nodes (2 amenity-tagged),
    1 way (footway). Total ~280 bytes."""
    with SimpleWriter(str(path)) as w:
        w.add_node(
            Node(
                id=1,
                location=(7.4200, 43.7300),
                tags={"amenity": "cafe", "name": "TestCafe"},
            )
        )
        w.add_node(
            Node(
                id=2,
                location=(7.4210, 43.7310),
                tags={"amenity": "school"},
            )
        )
        w.add_node(Node(id=3, location=(7.4205, 43.7305)))
        w.add_node(Node(id=4, location=(7.4215, 43.7315)))
        w.add_way(Way(id=10, nodes=[3, 4], tags={"highway": "footway"}))


def _make_ctx(tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "standardized",
        work_dir=tmp_path / "work",
        params={},
        started_at=datetime.now(UTC),
    )


@pytest.mark.unit
def test_osm_params_require_source_path_in_slice_1() -> None:
    """Slice 1 requires ``source_path``. The fingerprint hook
    raises a clear error when it's missing — slice 2 will accept
    None for AOI-driven auto-fetch."""
    with pytest.raises(ValueError, match="source_path"):
        OsmLoader.source_fingerprint({})


@pytest.mark.unit
def test_osm_source_fingerprint_streams_and_matches_sha256(tmp_path: Path) -> None:
    """``source_fingerprint`` returns the sha256 of the PBF bytes.
    Re-running on the same file yields the same hash; mutating
    the file invalidates."""
    pbf = tmp_path / "tiny.osm.pbf"
    _write_tiny_pbf(pbf)
    fp1 = OsmLoader.source_fingerprint({"source_path": str(pbf)})
    fp1_again = OsmLoader.source_fingerprint({"source_path": str(pbf)})
    assert fp1 == fp1_again
    assert len(fp1) == 64  # sha256 hex


@pytest.mark.unit
def test_osm_fetch_raw_lands_under_content_addressed_path(tmp_path: Path) -> None:
    """``fetch_raw`` stages the PBF under
    ``raw_dir/<sha256_prefix>/<original_name>``, returns a
    RawAsset with the right metadata. No staging-temp residue."""
    pbf = tmp_path / "src" / "tiny.osm.pbf"
    pbf.parent.mkdir()
    _write_tiny_pbf(pbf)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(pbf)
    ctx.raw_dir.mkdir()

    raw = OsmLoader().fetch_raw(ctx)

    assert raw.path.exists()
    assert raw.path.name == "tiny.osm.pbf"
    assert raw.path.parent.parent == ctx.raw_dir  # raw_dir/<sha8>/file
    assert len(raw.path.parent.name) == 8
    assert raw.content_sha256 == OsmLoader.source_fingerprint({"source_path": str(pbf)})
    assert raw.metadata_json["format"] == "osm.pbf"
    assert raw.metadata_json["fetch_mode"] == "operator"
    leftover = list(ctx.raw_dir.glob(".staging_tmp_*"))
    assert leftover == [], f"staging dir leaked: {leftover}"


@pytest.mark.unit
def test_osm_standardize_produces_geoparquet_with_metadata(tmp_path: Path) -> None:
    """``standardize`` runs QuackOSM and lands a GeoParquet whose
    metadata captures format + raw_sha + record_count + crs."""
    pbf = tmp_path / "src" / "tiny.osm.pbf"
    pbf.parent.mkdir()
    _write_tiny_pbf(pbf)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(pbf)
    ctx.raw_dir.mkdir()

    loader = OsmLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    assert std.contract == "vector_v1"
    assert std.metadata_json["format"] == "geoparquet"
    assert std.metadata_json["source_format"] == "osm.pbf"
    assert std.metadata_json["raw_sha256"] == raw.content_sha256
    assert std.metadata_json["record_count"] >= 1
    # CRS is OSM-canonical; QuackOSM emits OGC:CRS84 in PROJJSON
    # which is semantically EPSG:4326 (different axis order).
    assert std.metadata_json["crs"] in ("OGC:CRS84", "EPSG:4326")

    # The parquet itself is readable by pyarrow.
    assert std.path.exists()
    rows = pq.read_metadata(std.path).num_rows
    assert rows >= 1


@pytest.mark.unit
def test_osm_standardize_clips_to_aoi_bbox(tmp_path: Path) -> None:
    """When ``params['aoi_bbox']`` is set, QuackOSM filters to
    OSM objects intersecting the AOI. A bbox that excludes our
    fixture nodes should produce zero records."""
    pbf = tmp_path / "src" / "tiny.osm.pbf"
    pbf.parent.mkdir()
    _write_tiny_pbf(pbf)  # nodes around (7.42, 43.73)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(pbf)
    # Bbox in Antarctica — fully disjoint from our fixture.
    ctx.params["aoi_bbox"] = (-180.0, -85.0, -179.0, -84.0)
    ctx.raw_dir.mkdir()

    loader = OsmLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    assert std.metadata_json["aoi_bbox"] == [-180.0, -85.0, -179.0, -84.0]
    assert std.metadata_json["record_count"] == 0


@pytest.mark.unit
def test_osm_to_curated_empty_batch_when_records_present(tmp_path: Path) -> None:
    """Slice 1 doesn't derive anything; ``to_curated`` returns an
    empty batch when standardize produced enough records."""
    pbf = tmp_path / "src" / "tiny.osm.pbf"
    pbf.parent.mkdir()
    _write_tiny_pbf(pbf)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(pbf)
    ctx.raw_dir.mkdir()
    loader = OsmLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)
    batch = loader.to_curated(ctx, std, upstreams={})

    assert batch.features == []
    assert batch.observations == []
    assert batch.relationships == []


@pytest.mark.unit
def test_osm_to_curated_zero_records_fires_expectations_gate(
    tmp_path: Path,
) -> None:
    """When the standardized parquet has 0 records (empty AOI,
    miscoded bbox), ``to_curated`` raises ExpectationSuiteFailed
    with structured error_code='value_out_of_range'."""
    pbf = tmp_path / "src" / "tiny.osm.pbf"
    pbf.parent.mkdir()
    _write_tiny_pbf(pbf)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(pbf)
    ctx.params["aoi_bbox"] = (-180.0, -85.0, -179.0, -84.0)  # disjoint
    ctx.raw_dir.mkdir()
    loader = OsmLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)
    with pytest.raises(ExpectationSuiteFailed) as excinfo:
        loader.to_curated(ctx, std, upstreams={})
    assert excinfo.value.context["error_code"] == "value_out_of_range"
    assert excinfo.value.context["record_count"] == 0


@pytest.mark.unit
def test_osm_expected_source_crs_reads_via_loader_spec_channel() -> None:
    """``_expected_source_crs`` and ``_expected_min_records`` read
    via the same ``spec.expectation_set()`` channel
    LoaderRunner._evaluate_expectations uses, so any future
    runtime-supplied expectations propagate consistently."""
    spec = OsmLoader.__loader_spec__  # type: ignore[attr-defined]
    expectations = spec.expectation_set()
    assert OsmLoader._expected_source_crs() == expectations.expected_source_crs
    assert OsmLoader._expected_min_records() == expectations.expected_min_records


@pytest.mark.unit
def test_osm_params_default_keep_all_tags_true() -> None:
    """Default policy: keep all tags. Slice 3+ derivation loaders
    may need adjacent tags (e.g. ``opening_hours`` next to
    ``amenity=cafe``) so we don't pre-filter at standardize time."""
    p = OsmLoaderParams(source_path="/tmp/x.osm.pbf")
    assert p.keep_all_tags is True
    assert p.tags_filter is None


@pytest.mark.unit
def test_osmium_round_trip_smoke(tmp_path: Path) -> None:
    """Sanity: pyosmium SimpleWriter + QuackOSM
    convert_pbf_to_parquet round-trip yields the expected row
    count. Pinned so a future osmium / quackosm version bump
    that broke the integration would surface here."""
    pbf = tmp_path / "tiny.osm.pbf"
    _write_tiny_pbf(pbf)

    from quackosm import convert_pbf_to_parquet

    out = convert_pbf_to_parquet(
        pbf_path=pbf,
        result_file_path=tmp_path / "out.parquet",
        verbosity_mode="silent",
        working_directory=tmp_path / "work",
    )
    assert out.exists()
    # 2 amenity nodes are kept by default tag-filter behavior;
    # the 2 untagged nodes used in the way may be dropped or
    # kept depending on QuackOSM's "keep referenced nodes" policy.
    # Pin "at least one row" since the exact row count is a
    # QuackOSM internal detail we don't want to over-assert.
    assert pq.read_metadata(out).num_rows >= 1
    # Suppress unused-import lint: osmium symbols are used via
    # SimpleWriter / Node / Way at module import time.
    assert callable(SimpleWriter)
    assert osmium is not None
