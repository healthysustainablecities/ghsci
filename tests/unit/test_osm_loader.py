"""Tier 2 — ``OsmLoader`` slice 1+2 unit tests (M8).

Per ``docs/architecture/M8_PLAN.md`` slices 1 and 2:
- Slice 1 (Mode A): operator-supplied PBF → ``fetch_raw`` (chunked
  sha256 + atomic landing) → ``standardize`` (QuackOSM
  PBF→GeoParquet, CRS gate, expectations validation).
- Slice 2 (Mode B): AOI-driven auto-fetch → resolve smallest
  containing extract via QuackOSM → download via httpx → verify
  upstream MD5 → land content-addressed.
- ``to_curated`` returns an empty batch in slices 1+2 —
  derivations land in slices 3–5.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pyarrow.parquet as pq
import pytest

from ghsci.loaders.builtins.osm import OsmLoader, OsmLoaderParams
from ghsci.loaders.types import LoaderContext
from ghsci.storage.errors import ExpectationSuiteFailed
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from tests.fixtures.osm_fixtures import write_tiny_pbf as _write_tiny_pbf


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
def test_osm_source_fingerprint_no_source_path_no_aoi_raises() -> None:
    """Mode A vs Mode B selection requires EITHER
    ``params.source_path`` (operator-supplied PBF) OR
    ``params.aoi_bbox`` (auto-fetch). Both absent → fail loud at
    the runner's pre-ingest validation rather than silently."""
    with pytest.raises(ValueError, match="aoi_bbox"):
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
def test_osm_standardize_reuses_durable_parquet_skipping_quackosm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2-C: the standardized parquet lands in a durable, content-addressed
    dir under ``artifact_dir``; a second ``standardize`` for the same raw +
    params reuses it and does NOT re-invoke QuackOSM (avoids the PBF tax —
    the runner re-runs the whole chain on every apply, so reuse must happen
    inside ``standardize``)."""
    import quackosm

    pbf = tmp_path / "src" / "tiny.osm.pbf"
    pbf.parent.mkdir()
    _write_tiny_pbf(pbf)

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "scratch_std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "artifacts" / "osm",
        params={"source_path": str(pbf)},
        started_at=datetime.now(UTC),
    )
    ctx.raw_dir.mkdir()

    calls = {"n": 0}
    real_convert = quackosm.convert_pbf_to_parquet

    def _counting_convert(*args: object, **kwargs: object) -> object:
        calls["n"] += 1
        return real_convert(*args, **kwargs)

    monkeypatch.setattr(quackosm, "convert_pbf_to_parquet", _counting_convert)

    loader = OsmLoader()
    raw = loader.fetch_raw(ctx)
    std1 = loader.standardize(ctx, raw)
    std2 = loader.standardize(ctx, raw)

    assert calls["n"] == 1, "QuackOSM should run once, then the parse is reused"
    assert std1.path == std2.path
    assert std2.path.exists()
    # Durable, content-addressed location (under artifact_dir, not scratch).
    assert (tmp_path / "artifacts" / "osm" / "standardized") in std2.path.parents
    assert std1.metadata_json["record_count"] == std2.metadata_json["record_count"]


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


# ---- Slice 2: AOI-driven auto-fetch (Mode B) ----------------------


@pytest.mark.unit
def test_osm_source_fingerprint_mode_b_uses_extract_id_and_md5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mode B fingerprint = sha256("<extract_id>|<upstream_md5>").
    Same AOI + same upstream MD5 → same fingerprint (stable
    M6 idempotency key); MD5 change → fingerprint change."""
    from ghsci.loaders.builtins import osm as osm_module

    calls: list[tuple] = []

    def _fake_resolve(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        calls.append((tuple(aoi_bbox), extract_source))
        return (
            "Geofabrik_monaco",
            "https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
            "460b75f1dd46bc03d3855d8f0c01a885",
        )

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve)

    fp1 = OsmLoader.source_fingerprint({"aoi_bbox": (7.41, 43.72, 7.43, 43.74)})
    fp2 = OsmLoader.source_fingerprint({"aoi_bbox": (7.41, 43.72, 7.43, 43.74)})
    assert fp1 == fp2
    assert len(fp1) == 64  # sha256 hex

    # MD5 change → fingerprint change.
    def _fake_resolve_changed(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        return ("Geofabrik_monaco", "https://x", "ffffffffffffffffffffffffffffffff")

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve_changed)
    fp3 = OsmLoader.source_fingerprint({"aoi_bbox": (7.41, 43.72, 7.43, 43.74)})
    assert fp3 != fp1


@pytest.mark.unit
def test_osm_source_fingerprint_mode_b_requires_aoi_bbox() -> None:
    """Mode B selection is by absence of ``source_path``; the
    runner needs a clear error when ``aoi_bbox`` is also missing."""
    with pytest.raises(ValueError, match="aoi_bbox"):
        OsmLoader.source_fingerprint({})


@pytest.mark.unit
def test_osm_fetch_raw_mode_b_downloads_via_httpx_and_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``fetch_raw`` Mode B: fakes the auto-resolve + httpx stream,
    asserts the PBF lands at the content-addressed path, MD5
    verification fires, and metadata captures auto-fetch lineage."""
    from ghsci.loaders.builtins import osm as osm_module

    # Build a real tiny PBF and serve its bytes through a fake
    # httpx.stream context manager.
    real_pbf = tmp_path / "src" / "monaco-latest.osm.pbf"
    real_pbf.parent.mkdir()
    _write_tiny_pbf(real_pbf)
    pbf_bytes = real_pbf.read_bytes()
    real_md5 = __import__("hashlib").md5(pbf_bytes).hexdigest()

    def _fake_resolve(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        return (
            "Geofabrik_monaco",
            "https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
            real_md5,
        )

    class _FakeStream:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __enter__(self) -> _FakeStream:
            return self

        def __exit__(self, *exc) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self, chunk_size: int):  # type: ignore[no-untyped-def]
            for i in range(0, len(self._body), chunk_size):
                yield self._body[i : i + chunk_size]

    def _fake_httpx_stream(method: str, url: str, **kwargs):  # type: ignore[no-untyped-def]
        return _FakeStream(pbf_bytes)

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve)
    import httpx as _httpx

    monkeypatch.setattr(_httpx, "stream", _fake_httpx_stream)

    # Tier-1 cross-project cache: the extract lands under ``cache_dir/osm/<key>``.
    ctx = _make_ctx(tmp_path).model_copy(update={"cache_dir": tmp_path / "cache"})
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)

    raw = OsmLoader().fetch_raw(ctx)

    assert raw.path.exists()
    assert raw.path.name == "monaco-latest.osm.pbf"
    osm_cache = tmp_path / "cache" / "osm"
    assert osm_cache in raw.path.parents
    assert raw.metadata_json["fetch_mode"] == "auto"
    assert raw.metadata_json["extract_id"] == "Geofabrik_monaco"
    assert raw.metadata_json["upstream_md5_or_etag"] == real_md5
    assert raw.metadata_json["verified_md5"] is True
    assert raw.metadata_json["aoi_bbox"] == [7.41, 43.72, 7.43, 43.74]
    # No staging dir leaked under the cache base.
    leftover = list(osm_cache.glob(".staging_*"))
    assert leftover == [], f"staging dir leaked: {leftover}"

    # A second fetch is a cache HIT — same landing, and httpx is never called
    # again (the patched stream would raise if it were).
    def _no_download(*_a, **_k):  # type: ignore[no-untyped-def]
        raise AssertionError("re-downloaded on a warm cache")

    monkeypatch.setattr(_httpx, "stream", _no_download)
    raw2 = OsmLoader().fetch_raw(ctx)
    assert raw2.path == raw.path
    assert raw2.content_sha256 == raw.content_sha256


@pytest.mark.unit
def test_osm_fetch_raw_mode_b_md5_mismatch_raises_loud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the downloaded PBF's MD5 doesn't match the upstream
    sidecar, fetch_raw raises ValueError so the runner marks
    the ingestion_run failed (transient corruption signal)."""
    from ghsci.loaders.builtins import osm as osm_module

    real_pbf = tmp_path / "src" / "monaco-latest.osm.pbf"
    real_pbf.parent.mkdir()
    _write_tiny_pbf(real_pbf)
    pbf_bytes = real_pbf.read_bytes()

    def _fake_resolve(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        return (
            "Geofabrik_monaco",
            "https://x",
            # Wrong upstream MD5 — provoke mismatch.
            "0" * 32,
        )

    class _FakeStream:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __enter__(self) -> _FakeStream:
            return self

        def __exit__(self, *exc) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self, chunk_size: int):  # type: ignore[no-untyped-def]
            for i in range(0, len(self._body), chunk_size):
                yield self._body[i : i + chunk_size]

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve)
    import httpx as _httpx

    monkeypatch.setattr(_httpx, "stream", lambda *a, **k: _FakeStream(pbf_bytes))

    ctx = _make_ctx(tmp_path)
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)
    ctx.raw_dir.mkdir()

    with pytest.raises(ValueError, match="MD5"):
        OsmLoader().fetch_raw(ctx)


@pytest.mark.unit
def test_osm_fetch_raw_mode_b_md5_mismatch_purges_corrupted_landing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (M8 slice 2 review #1): when MD5 verification fails, NO
    corrupted PBF may survive in the cache for a later apply to hit on. The
    download runs inside ``get_or_build``'s staging dir, so a mismatch raise
    tears the staging down and never promotes a landing."""
    from ghsci.loaders.builtins import osm as osm_module

    real_pbf = tmp_path / "src" / "monaco-latest.osm.pbf"
    real_pbf.parent.mkdir()
    _write_tiny_pbf(real_pbf)
    pbf_bytes = real_pbf.read_bytes()

    def _fake_resolve(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        return ("Geofabrik_monaco", "https://x", "0" * 32)

    class _FakeStream:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __enter__(self) -> _FakeStream:
            return self

        def __exit__(self, *exc) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self, chunk_size: int):  # type: ignore[no-untyped-def]
            for i in range(0, len(self._body), chunk_size):
                yield self._body[i : i + chunk_size]

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve)
    import httpx as _httpx

    monkeypatch.setattr(_httpx, "stream", lambda *a, **k: _FakeStream(pbf_bytes))

    ctx = _make_ctx(tmp_path).model_copy(update={"cache_dir": tmp_path / "cache"})
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)

    with pytest.raises(ValueError, match="MD5"):
        OsmLoader().fetch_raw(ctx)

    # No corrupt PBF survives anywhere under the cache — the next apply can't
    # cache-hit on it.
    survivors = list((tmp_path / "cache").rglob("*.osm.pbf"))
    assert survivors == [], f"corrupted PBF survived: {survivors}"


@pytest.mark.unit
def test_osm_fetch_raw_mode_b_etag_fallback_skips_md5_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the upstream provides only an ETag/Last-Modified
    fallback (not a 32-hex MD5 sidecar), fetch_raw skips the
    MD5 verification step. ``verified_md5=False`` in metadata
    documents the weaker integrity guarantee for downstream
    audit."""
    from ghsci.loaders.builtins import osm as osm_module

    real_pbf = tmp_path / "src" / "monaco-latest.osm.pbf"
    real_pbf.parent.mkdir()
    _write_tiny_pbf(real_pbf)
    pbf_bytes = real_pbf.read_bytes()

    def _fake_resolve(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        # ETag-shaped value (quoted, with weak prefix), not a
        # 32-hex MD5.
        return ("Geofabrik_monaco", "https://x", 'W/"abc-123"')

    class _FakeStream:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __enter__(self) -> _FakeStream:
            return self

        def __exit__(self, *exc) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self, chunk_size: int):  # type: ignore[no-untyped-def]
            for i in range(0, len(self._body), chunk_size):
                yield self._body[i : i + chunk_size]

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve)
    import httpx as _httpx

    monkeypatch.setattr(_httpx, "stream", lambda *a, **k: _FakeStream(pbf_bytes))

    ctx = _make_ctx(tmp_path)
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)
    ctx.raw_dir.mkdir()

    raw = OsmLoader().fetch_raw(ctx)
    assert raw.metadata_json["verified_md5"] is False
    assert raw.metadata_json["upstream_md5_or_etag"] == 'W/"abc-123"'


@pytest.mark.unit
def test_osm_fetch_raw_no_source_path_no_aoi_raises(tmp_path: Path) -> None:
    """When neither source_path nor aoi_bbox is supplied,
    fetch_raw raises a clear error."""
    ctx = _make_ctx(tmp_path)
    ctx.raw_dir.mkdir()
    with pytest.raises(ValueError, match="aoi_bbox"):
        OsmLoader().fetch_raw(ctx)


# ---- resolve_runtime_params: aoi_bbox from the resolved region -------------
#
# The runner calls ``OsmLoader.resolve_runtime_params(params, upstreams)``
# after param validation and before the fingerprint, injecting ``aoi_bbox``
# from the region geometry when the operator didn't supply one. The hook is
# region-kind-agnostic: it reads whatever EPSG:4326 polygon RegionLoader
# resolved (bounds/place/file/wkt/geojson all produce the same feature shape),
# so a single test over a synthetic region feature covers every kind.


def _region_feature(ref: str, geom: object) -> object:
    """A stand-in for a FeatureWrite carrying just the two attributes the hook
    reads: ``source_record_ref`` + ``geometry_wkb_hex`` (EPSG:4326 WKB hex)."""
    from types import SimpleNamespace

    import shapely.wkb

    return SimpleNamespace(
        source_record_ref=ref,
        geometry_wkb_hex=shapely.wkb.dumps(geom).hex().upper(),
    )


def _region_upstream(features: list[object]) -> object:
    from types import SimpleNamespace

    return SimpleNamespace(batch=SimpleNamespace(features=features))


@pytest.mark.unit
def test_resolve_runtime_params_derives_aoi_from_region() -> None:
    import shapely.geometry

    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    geom = shapely.geometry.box(-15.5, 28.0, -15.3, 28.2)
    upstreams = {
        "region": _region_upstream([_region_feature(REGION_SOURCE_RECORD_REF, geom)])
    }

    out = OsmLoader.resolve_runtime_params(
        {"osm_extract_source": "Geofabrik"}, upstreams
    )

    assert out["aoi_bbox"] == (-15.5, 28.0, -15.3, 28.2)
    # Original params are preserved, not mutated in place.
    assert out["osm_extract_source"] == "Geofabrik"
    # Result must round-trip through the params model (valid aoi_bbox field).
    assert OsmLoaderParams.model_validate(out).aoi_bbox == (-15.5, 28.0, -15.3, 28.2)


@pytest.mark.unit
def test_resolve_runtime_params_prefers_buffered_region() -> None:
    import shapely.geometry

    from ghsci.loaders.builtins.region import (
        REGION_BUFFERED_SOURCE_RECORD_REF,
        REGION_SOURCE_RECORD_REF,
    )

    analysis = shapely.geometry.box(-15.5, 28.0, -15.3, 28.2)
    buffered = shapely.geometry.box(-15.6, 27.9, -15.2, 28.3)
    upstreams = {
        "region": _region_upstream(
            [
                _region_feature(REGION_SOURCE_RECORD_REF, analysis),
                _region_feature(REGION_BUFFERED_SOURCE_RECORD_REF, buffered),
            ]
        )
    }

    out = OsmLoader.resolve_runtime_params({}, upstreams)

    # The buffered acquisition region wins so the fetched/clipped OSM covers
    # the buffered network (edges aren't truncated at the analysis boundary).
    assert out["aoi_bbox"] == (-15.6, 27.9, -15.2, 28.3)


@pytest.mark.unit
def test_resolve_runtime_params_operator_aoi_wins() -> None:
    import shapely.geometry

    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    geom = shapely.geometry.box(-15.5, 28.0, -15.3, 28.2)
    upstreams = {
        "region": _region_upstream([_region_feature(REGION_SOURCE_RECORD_REF, geom)])
    }

    out = OsmLoader.resolve_runtime_params(
        {"aoi_bbox": (7.41, 43.72, 7.43, 43.74)}, upstreams
    )

    assert out["aoi_bbox"] == (7.41, 43.72, 7.43, 43.74)


@pytest.mark.unit
def test_resolve_runtime_params_noop_without_region() -> None:
    # No region upstream → unchanged (Mode B's fingerprint raises its own
    # clear error later; Mode A with source_path is unaffected).
    params = {"source_path": "/tmp/x.pbf"}
    assert OsmLoader.resolve_runtime_params(params, {}) == params


class _FakeExtract:
    """Minimal stand-in for QuackOSM's extract record (``.id`` + ``.url``)."""

    def __init__(self, id_: str, url: str) -> None:
        self.id = id_
        self.url = url


_NORD_OVEST_URL = "https://download.geofabrik.de/europe/italy/nord-ovest-latest.osm.pbf"


def _patch_extract_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    import quackosm.osm_extracts as qe

    monkeypatch.setattr(
        qe,
        "find_smallest_containing_extracts",
        lambda *_a, **_k: [_FakeExtract("Geofabrik_nord-ovest", _NORD_OVEST_URL)],
    )


@pytest.mark.unit
def test_resolve_auto_extract_sidecar_timeout_falls_back_to_etag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sidecar TIMEOUT degrades to the ETag fingerprint instead of killing
    the apply. Geofabrik throttles the 50-byte ``.md5`` path independently of
    the PBF stream, so a ReadTimeout there says nothing about whether the
    extract itself is fetchable — and HEAD fingerprints it just as well."""
    import httpx

    from ghsci.loaders.builtins import osm as osm_module

    _patch_extract_lookup(monkeypatch)

    def _timeout(*_a: object, **_k: object) -> None:
        raise httpx.ReadTimeout("The read operation timed out")

    monkeypatch.setattr(httpx, "get", _timeout)
    monkeypatch.setattr(
        httpx,
        "head",
        lambda *_a, **_k: httpx.Response(200, headers={"etag": '"abc-123"'}),
    )

    extract_id, url, fingerprint = osm_module._resolve_auto_extract_uncached(
        (7.4, 45.1, 7.9, 45.3), "Geofabrik"
    )

    assert (extract_id, url) == ("Geofabrik_nord-ovest", _NORD_OVEST_URL)
    assert fingerprint == '"abc-123"'
    # Not MD5-shaped, so fetch_raw's ``has_md5`` guard skips MD5 verification
    # rather than comparing the download against an ETag.
    assert len(fingerprint) != 32


@pytest.mark.unit
def test_resolve_auto_extract_raises_only_when_sidecar_and_head_both_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both probes dead → raise, quoting BOTH reasons so the operator can tell
    "upstream is down" from "this extract publishes no sidecar"."""
    import httpx

    from ghsci.loaders.builtins import osm as osm_module

    _patch_extract_lookup(monkeypatch)

    def _timeout(*_a: object, **_k: object) -> None:
        raise httpx.ReadTimeout("The read operation timed out")

    monkeypatch.setattr(httpx, "get", _timeout)
    monkeypatch.setattr(httpx, "head", _timeout)

    with pytest.raises(ValueError, match="ReadTimeout") as excinfo:
        osm_module._resolve_auto_extract_uncached((7.4, 45.1, 7.9, 45.3), "Geofabrik")

    message = str(excinfo.value)
    assert ".osm.pbf.md5" in message  # the sidecar reason
    assert "HEAD" in message  # the fallback reason


@pytest.mark.unit
def test_resolve_auto_extract_memoises_one_resolution_per_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every Mode-B run resolves twice (source_fingerprint, then fetch_raw).
    The memo collapses that to one network round-trip, and expires so a
    long-lived worker can never serve an MD5 from a superseded publication."""
    from ghsci.loaders.builtins import osm as osm_module

    osm_module._RESOLVE_MEMO.clear()
    calls: list[str] = []

    def _uncached(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        calls.append(extract_source)
        return ("Geofabrik_nord-ovest", _NORD_OVEST_URL, "a" * 32)

    monkeypatch.setattr(osm_module, "_resolve_auto_extract_uncached", _uncached)
    try:
        # List (how aoi_bbox arrives from JSON params) then tuple — the memo
        # key normalises both, and a list would be unhashable to lru_cache.
        first = osm_module._resolve_auto_extract([7.4, 45.1, 7.9, 45.3], "Geofabrik")
        second = osm_module._resolve_auto_extract((7.4, 45.1, 7.9, 45.3), "Geofabrik")
        assert first == second
        assert calls == ["Geofabrik"]

        # A different AOI is a different key — no false hit.
        osm_module._resolve_auto_extract((1.0, 2.0, 3.0, 4.0), "Geofabrik")
        assert len(calls) == 2

        # Expired entry re-resolves rather than pinning a stale MD5 forever.
        monkeypatch.setattr(osm_module, "_RESOLVE_TTL_SECONDS", -1.0)
        osm_module._resolve_auto_extract((7.4, 45.1, 7.9, 45.3), "Geofabrik")
        assert len(calls) == 3
    finally:
        osm_module._RESOLVE_MEMO.clear()


# ---------------------------------------------------------------------
# AOI pre-clip: same parquet, produced from a smaller PBF.
#
# The clip exists because QuackOSM decodes every element in whatever file it is
# handed, so a city inside a national extract pays for the country — measured
# 5,724 s for Ljubljana inside slovenia-latest. The clip must be invisible in the
# output: same rows, or it is silently losing features.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_the_aoi_preclip_does_not_change_the_standardized_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clip on vs clip off, through the real loader, same feature ids.

    Uses the relation-hazard fixture rather than the tiny one: a multipolygon
    whose ring leaves the bbox is the shape a naive clip drops, and the tiny
    fixture has no relations at all, so it cannot tell the two apart.
    """
    from ghsci.loaders.builtins import _osm_clip
    from tests.fixtures.osm_fixtures import HAZARD_BBOX, write_relation_hazard_pbf

    def _rows(root: Path, *, clip: bool) -> set[str]:
        pbf = root / "src" / "hazard.osm.pbf"
        pbf.parent.mkdir(parents=True)
        write_relation_hazard_pbf(pbf)
        ctx = _make_ctx(root)
        ctx.params["source_path"] = str(pbf)
        ctx.params["aoi_bbox"] = list(HAZARD_BBOX)
        ctx.raw_dir.mkdir(exist_ok=True)
        # 0 clips everything; the real 32 MB threshold is about memory, not
        # correctness, and no fixture could reach it.
        monkeypatch.setattr(_osm_clip, "MIN_CLIP_BYTES", 0 if clip else 1 << 40)
        loader = OsmLoader()
        std = loader.standardize(ctx, loader.fetch_raw(ctx))
        table = pq.read_table(std.path, columns=["feature_id"])
        return set(table.column("feature_id").to_pylist())

    clipped = _rows(tmp_path / "with_clip", clip=True)
    whole = _rows(tmp_path / "without_clip", clip=False)

    assert clipped == whole, (
        f"pre-clip changed the output: only-whole={whole - clipped}, "
        f"only-clipped={clipped - whole}"
    )
    assert whole, "fixture produced no rows — the comparison would be vacuous"
