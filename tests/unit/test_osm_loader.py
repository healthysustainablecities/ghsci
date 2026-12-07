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
from types import SimpleNamespace
from uuid import uuid4

import pyarrow.parquet as pq
import pytest

from ghsci.loaders._download import bind_download_progress
from ghsci.loaders.builtins.osm import (
    OsmExtractResolution,
    OsmLoader,
    OsmLoaderParams,
    OsmUpstreamValidator,
)
from ghsci.loaders.builtins.osm_assets import (
    PREPARED_OSM_METADATA_KEY,
    PreparedOsmAsset,
)
from ghsci.loaders.pins import SourcePinUnavailable
from ghsci.loaders.types import LoaderContext, ResolvedSource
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


def _resolution(
    value: str, *, kind: str = "md5", url: str = "https://x/monaco.osm.pbf"
) -> OsmExtractResolution:
    return OsmExtractResolution(
        extract_id="Geofabrik_monaco",
        url=url,
        validator=OsmUpstreamValidator.model_validate({"kind": kind, "value": value}),
    )


@pytest.mark.unit
def test_osm_source_resolution_no_source_path_no_aoi_raises() -> None:
    """Mode A vs Mode B selection requires EITHER
    ``params.source_path`` (operator-supplied PBF) OR
    ``params.aoi_bbox`` (auto-fetch). Both absent → fail loud at
    the runner's pre-ingest validation rather than silently."""
    with pytest.raises(ValueError, match="aoi_bbox"):
        OsmLoader.resolve_source_with_context(
            {},
            cache_catalog_path=None,
            cache_enabled=False,
            source_update_mode="use_available",
            pinned={},
        )


@pytest.mark.unit
def test_osm_source_resolution_streams_and_matches_sha256(tmp_path: Path) -> None:
    """Source resolution returns the sha256 of the PBF bytes.
    Re-running on the same file yields the same hash; mutating
    the file invalidates."""
    pbf = tmp_path / "tiny.osm.pbf"
    _write_tiny_pbf(pbf)
    kwargs = {
        "cache_catalog_path": None,
        "cache_enabled": False,
        "source_update_mode": "use_available",
        "pinned": {},
    }
    fp1 = OsmLoader.resolve_source_with_context({"source_path": str(pbf)}, **kwargs)[
        ""
    ].identity_sha256
    fp1_again = OsmLoader.resolve_source_with_context(
        {"source_path": str(pbf)}, **kwargs
    )[""].identity_sha256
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
    import hashlib

    assert raw.content_sha256 == hashlib.sha256(pbf.read_bytes()).hexdigest()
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
    prepared = PreparedOsmAsset.model_validate(
        std.metadata_json[PREPARED_OSM_METADATA_KEY]
    )
    assert prepared.path == raw.path
    assert prepared.content_sha256 == raw.content_sha256
    assert prepared.completeness_strategy == "source_passthrough"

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
def test_osm_prepared_pbf_is_durable_reused_and_checksum_validated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A large-source AOI extraction is one durable, fail-closed operation."""
    from ghsci.loaders.builtins import osm as osm_module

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
        params={
            "source_path": str(pbf),
            "aoi_bbox": (7.40, 43.70, 7.45, 43.76),
        },
        started_at=datetime.now(UTC),
    )
    ctx.raw_dir.mkdir()
    monkeypatch.setattr(osm_module._osm_clip, "MIN_CLIP_BYTES", 0)
    monkeypatch.setattr(osm_module._osm_clip, "_native_osmium_executable", lambda: None)
    calls = {"n": 0}
    real_clip = osm_module.clip_pbf_to_bbox

    def _counting_clip(*args: object, **kwargs: object) -> bool:
        calls["n"] += 1
        return real_clip(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(osm_module, "clip_pbf_to_bbox", _counting_clip)
    loader = OsmLoader()
    raw = loader.fetch_raw(ctx)
    first = loader.standardize(ctx, raw)
    second = loader.standardize(ctx, raw)
    prepared = PreparedOsmAsset.model_validate(
        second.metadata_json[PREPARED_OSM_METADATA_KEY]
    )

    assert calls["n"] == 1
    assert first.path == second.path
    assert prepared.completeness_strategy == (
        "legacy_complete_references_depth_2_fallback"
    )
    assert prepared.path.is_file()
    assert (tmp_path / "artifacts" / "osm" / "prepared") in prepared.path.parents

    prepared.path.write_bytes(prepared.path.read_bytes() + b"corrupt")
    with pytest.raises(ValueError, match="size does not match"):
        loader.standardize(ctx, raw)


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
def test_osm_source_resolution_mode_b_uses_extract_id_and_typed_md5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mode B fingerprint = sha256("<extract_id>|<upstream_md5>").
    Same AOI + same upstream MD5 → same fingerprint (stable
    M6 idempotency key); MD5 change → fingerprint change."""
    from ghsci.loaders.builtins import osm as osm_module

    calls: list[tuple] = []

    def _fake_resolve(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        calls.append((tuple(aoi_bbox), extract_source))
        return _resolution(
            "460b75f1dd46bc03d3855d8f0c01a885",
            url="https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
        )

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve)

    kwargs = {
        "cache_catalog_path": None,
        "cache_enabled": False,
        "source_update_mode": "use_available",
        "pinned": {},
    }
    fp1 = OsmLoader.resolve_source_with_context(
        {"aoi_bbox": (7.41, 43.72, 7.43, 43.74)}, **kwargs
    )[""].identity_sha256
    fp2 = OsmLoader.resolve_source_with_context(
        {"aoi_bbox": (7.41, 43.72, 7.43, 43.74)}, **kwargs
    )[""].identity_sha256
    assert fp1 == fp2
    assert len(fp1) == 64  # sha256 hex

    # MD5 change → fingerprint change.
    def _fake_resolve_changed(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        return _resolution("ffffffffffffffffffffffffffffffff")

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve_changed)
    fp3 = OsmLoader.resolve_source_with_context(
        {"aoi_bbox": (7.41, 43.72, 7.43, 43.74)}, **kwargs
    )[""].identity_sha256
    assert fp3 != fp1


@pytest.mark.unit
def test_osm_source_resolution_mode_b_requires_aoi_bbox() -> None:
    """Mode B selection is by absence of ``source_path``; the
    runner needs a clear error when ``aoi_bbox`` is also missing."""
    with pytest.raises(ValueError, match="aoi_bbox"):
        OsmLoader.resolve_source_with_context(
            {},
            cache_catalog_path=None,
            cache_enabled=False,
            source_update_mode="use_available",
            pinned={},
        )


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
        return _resolution(
            real_md5,
            url="https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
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
    assert raw.metadata_json["upstream_validator"] == real_md5
    assert raw.metadata_json["upstream_validator_kind"] == "md5"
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


class _Sidecar:
    """What ``httpx.get`` answers for an ``.md5`` sidecar."""

    status_code = 200

    def __init__(self, md5: str) -> None:
        self.text = f"{md5}  monaco-latest.osm.pbf\n"


@pytest.mark.unit
def test_osm_fetch_raw_mode_b_md5_mismatch_raises_loud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the downloaded PBF's MD5 doesn't match the upstream
    sidecar, fetch_raw raises ValueError so the runner marks
    the ingestion_run failed. The sidecar still naming the pinned
    MD5 is what makes it corruption in transit."""
    from ghsci.loaders.builtins import osm as osm_module

    real_pbf = tmp_path / "src" / "monaco-latest.osm.pbf"
    real_pbf.parent.mkdir()
    _write_tiny_pbf(real_pbf)
    pbf_bytes = real_pbf.read_bytes()

    def _fake_resolve(aoi_bbox, extract_source, **_kwargs):  # type: ignore[no-untyped-def]
        return _resolution("0" * 32)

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
    monkeypatch.setattr(_httpx, "get", lambda *a, **k: _Sidecar("0" * 32))

    ctx = _make_ctx(tmp_path)
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)
    ctx.raw_dir.mkdir()

    with pytest.raises(ValueError, match="MD5") as caught:
        OsmLoader().fetch_raw(ctx)
    assert not isinstance(caught.value, SourcePinUnavailable)
    assert "damaged in transit" in str(caught.value)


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
        return _resolution("0" * 32)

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
    monkeypatch.setattr(_httpx, "get", lambda *a, **k: _Sidecar("0" * 32))

    ctx = _make_ctx(tmp_path).model_copy(update={"cache_dir": tmp_path / "cache"})
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)

    with pytest.raises(ValueError, match="MD5"):
        OsmLoader().fetch_raw(ctx)

    # No corrupt PBF survives anywhere under the cache — the next apply can't
    # cache-hit on it.
    survivors = list((tmp_path / "cache").rglob("*.osm.pbf"))
    assert survivors == [], f"corrupted PBF survived: {survivors}"


class _BodyStream:
    """``httpx.stream`` serving one body."""

    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> _BodyStream:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self, chunk_size: int):  # type: ignore[no-untyped-def]
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]


@pytest.mark.unit
def test_osm_md5_mismatch_from_a_newer_extract_is_an_unavailable_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source pinned to yesterday's MD5 meets today's file once its own copy
    has left the cache. When the sidecar now names exactly the bytes that
    arrived, that is a newer extract, not corruption: rerunning cannot help,
    and the failure says so with a code the run's diagnosis carries."""
    import hashlib

    import httpx as _httpx

    from ghsci.diagnostics import FailureEnvelopeFactory
    from ghsci.loaders.builtins import osm as osm_module
    from ghsci.redaction import Redactor

    newer = tmp_path / "src" / "monaco-latest.osm.pbf"
    newer.parent.mkdir()
    _write_tiny_pbf(newer)
    newer_bytes = newer.read_bytes()
    newer_md5 = hashlib.md5(newer_bytes).hexdigest()  # noqa: S324
    monkeypatch.setattr(
        osm_module, "_resolve_auto_extract", lambda *a, **k: _resolution("0" * 32)
    )
    monkeypatch.setattr(_httpx, "stream", lambda *a, **k: _BodyStream(newer_bytes))
    monkeypatch.setattr(_httpx, "get", lambda *a, **k: _Sidecar(newer_md5))
    ctx = _make_ctx(tmp_path).model_copy(update={"cache_dir": tmp_path / "cache"})
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)

    with pytest.raises(SourcePinUnavailable) as caught:
        OsmLoader().fetch_raw(ctx)

    assert caught.value.error_code == "source_pin_unavailable"
    assert caught.value.dataset == "OpenStreetMap extract"
    assert "corruption" not in str(caught.value)
    assert "Check for source updates" in str(caught.value)
    # The newer bytes never stand in for the pinned ones under their key.
    assert list((tmp_path / "cache").rglob("*.osm.pbf")) == []
    envelope = FailureEnvelopeFactory(
        redactor=Redactor(tmp_path), runtime_manifest=lambda: {}
    ).from_exception(caught.value, component="loader.osm", operation="execute")
    assert envelope.error_subtype == "source_pin_unavailable"


@pytest.mark.unit
def test_osm_pinned_bytes_refuse_a_validator_that_outlived_its_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ETag pin has no checksum to fail, so a server reusing the ETag for
    another file would land that file under the pinned identity. A source
    whose bytes are pinned accepts only those bytes."""
    import hashlib

    import httpx as _httpx

    from ghsci.loaders.builtins import osm as osm_module

    pinned = tmp_path / "src" / "monaco-latest.osm.pbf"
    pinned.parent.mkdir()
    _write_tiny_pbf(pinned)
    pinned_sha256 = hashlib.sha256(pinned.read_bytes()).hexdigest()

    class _Pins:
        """The source catalog, holding a project pinned to ``pinned``."""

        def pinned_content_sha256(self, **_kwargs: object) -> str:
            return pinned_sha256

    monkeypatch.setattr(
        osm_module,
        "_resolve_auto_extract_for_policy",
        lambda *a, **k: _resolution('"snapshot-v1"', kind="etag"),
    )
    monkeypatch.setattr(osm_module, "source_catalog_for", lambda _path: _Pins())
    monkeypatch.setattr(
        _httpx, "stream", lambda *a, **k: _BodyStream(b"another file entirely")
    )
    resolved = OsmLoader.resolve_source_with_context(
        {"aoi_bbox": (7.41, 43.72, 7.43, 43.74)},
        cache_catalog_path=tmp_path / "global.sqlite",
        cache_enabled=True,
        source_update_mode="use_available",
        pinned={},
    )[""]
    assert resolved.content_sha256 == pinned_sha256
    # Geofabrik replaces each region's file every day.
    assert resolved.metadata["replaced_in_place"] is True
    ctx = _make_ctx(tmp_path).model_copy(
        update={"cache_dir": tmp_path / "cache", "resolved_sources": {"": resolved}}
    )
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)

    with pytest.raises(SourcePinUnavailable, match="SHA-256"):
        OsmLoader().fetch_raw(ctx)
    assert list((tmp_path / "cache").rglob("*.osm.pbf")) == []


@pytest.mark.unit
def test_osm_a_pinned_extract_is_reused_without_resolving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project's pin is the extract it reads: neither the network nor the
    shared latest selection is consulted, whatever another project moved it to."""
    from ghsci.loaders.builtins import osm as osm_module

    monkeypatch.setattr(
        osm_module,
        "_resolve_auto_extract_for_policy",
        lambda *a, **k: pytest.fail("a pinned extract must not be re-resolved"),
    )
    params = {"aoi_bbox": (7.41, 43.72, 7.43, 43.74)}
    selector = OsmLoader.source_selector(params)[""]
    pin = ResolvedSource(
        source_key=selector,
        provider="osm_extract",
        source_uri="https://x/monaco.osm.pbf",
        identity_sha256="monday",
        content_sha256="a" * 64,
        validator_kind="md5",
        validator_value="0" * 32,
        selector_fingerprint=selector,
        resolved_at=datetime.now(UTC),
        metadata={"extract_id": "Geofabrik_monaco"},
    )

    resolved = OsmLoader.resolve_source_with_context(
        params,
        cache_catalog_path=tmp_path / "global.sqlite",
        cache_enabled=True,
        source_update_mode="use_available",
        pinned={"": pin},
    )

    assert resolved == {"": pin}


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
        return _resolution('W/"abc-123"', kind="etag")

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
    assert raw.metadata_json["upstream_validator"] == 'W/"abc-123"'
    assert raw.metadata_json["upstream_validator_kind"] == "etag"


@pytest.mark.unit
def test_osm_download_resumes_only_after_matching_partial_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from ghsci.loaders.builtins import osm as osm_module

    monkeypatch.setattr(
        osm_module,
        "_resolve_auto_extract",
        lambda *_a, **_k: _resolution('"snapshot-v1"', kind="etag"),
    )
    monkeypatch.setattr(osm_module.time, "sleep", lambda _delay: None)
    calls: list[dict[str, str]] = []

    class _Stream:
        def __init__(self, resumed: bool) -> None:
            self.status_code = 206 if resumed else 200
            # A resumed body declares only the bytes still to come.
            self.headers = (
                {"content-range": "bytes 4-7/8", "content-length": "4"}
                if resumed
                else {"content-length": "8"}
            )
            self._resumed = resumed

        def __enter__(self) -> _Stream:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self, _chunk_size: int):  # type: ignore[no-untyped-def]
            if self._resumed:
                yield b"efgh"
                return
            yield b"abcd"
            raise httpx.ReadError("connection reset")

    def _stream(*_args, headers: dict[str, str], **_kwargs):  # type: ignore[no-untyped-def]
        calls.append(headers)
        return _Stream(resumed=len(calls) == 2)

    monkeypatch.setattr(httpx, "stream", _stream)
    ctx = _make_ctx(tmp_path)
    ctx.params["aoi_bbox"] = (7.41, 43.72, 7.43, 43.74)
    progress: list[tuple[int, int | None]] = []

    with bind_download_progress(lambda done, total: progress.append((done, total))):
        raw = OsmLoader().fetch_raw(ctx)

    assert raw.path.read_bytes() == b"abcdefgh"
    assert calls == [
        {},
        {"Range": "bytes=4-", "If-Range": '"snapshot-v1"'},
    ]
    # Counted across the resume against the whole file, not restarted.
    assert progress == [(4, 8), (8, 8)]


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

    import shapely.wkb

    return SimpleNamespace(
        source_record_ref=ref,
        geometry_wkb_hex=shapely.wkb.dumps(geom).hex().upper(),
    )


def _region_upstream(features: list[object]) -> object:

    return SimpleNamespace(batch=SimpleNamespace(features=features))


@pytest.mark.unit
def test_resolve_runtime_params_derives_aoi_from_region() -> None:
    import shapely.geometry

    from ghsci.loaders.builtins._upstreams import region_aoi_bbox
    from ghsci.loaders.builtins.osm_network_extract import NETWORK_GUARD_M
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    geom = shapely.geometry.box(-15.5, 28.0, -15.3, 28.2)
    upstreams = {
        "region": _region_upstream([_region_feature(REGION_SOURCE_RECORD_REF, geom)])
    }

    out = OsmLoader.resolve_runtime_params(
        {"osm_extract_source": "Geofabrik"}, upstreams
    )

    expected_bbox = region_aoi_bbox(
        upstreams["region"],
        margin_m=NETWORK_GUARD_M,
    )
    assert out["aoi_bbox"] == expected_bbox
    # Original params are preserved, not mutated in place.
    assert out["osm_extract_source"] == "Geofabrik"
    # Result must round-trip through the params model (valid aoi_bbox field).
    assert OsmLoaderParams.model_validate(out).aoi_bbox == expected_bbox


@pytest.mark.unit
def test_resolve_runtime_params_prefers_buffered_region() -> None:
    import shapely.geometry

    from ghsci.loaders.builtins._upstreams import region_aoi_bbox
    from ghsci.loaders.builtins.osm_network_extract import NETWORK_GUARD_M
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
    assert out["aoi_bbox"] == region_aoi_bbox(
        upstreams["region"],
        margin_m=NETWORK_GUARD_M,
    )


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
    """Minimal stand-in for osmfinder's extract record (``.id`` + ``.url`` +
    ``.geometry``, which the strict containment gate reads)."""

    def __init__(self, id_: str, url: str, geometry: object | None = None) -> None:
        import shapely.geometry

        self.id = id_
        self.url = url
        # Covers any AOI these tests resolve, so the fingerprint-focused tests
        # exercise the sidecar paths rather than the containment fallback.
        self.geometry = (
            shapely.geometry.box(-180, -90, 180, 90) if geometry is None else geometry
        )


_NORD_OVEST_URL = "https://download.geofabrik.de/europe/italy/nord-ovest-latest.osm.pbf"


def _patch_extract_lookup(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    """Answer every lookup with a covering pick; returns each call's kwargs."""
    import osmfinder

    calls: list[dict[str, object]] = []

    def _lookup(*_a: object, **kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            extracts=[_FakeExtract("Geofabrik_nord-ovest", _NORD_OVEST_URL)]
        )

    monkeypatch.setattr(osmfinder, "find_extracts_by_geometry", _lookup)
    return calls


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

    resolution = osm_module._resolve_auto_extract((7.4, 45.1, 7.9, 45.3), "Geofabrik")

    assert (resolution.extract_id, resolution.url) == (
        "Geofabrik_nord-ovest",
        _NORD_OVEST_URL,
    )
    assert resolution.validator.kind == "etag"
    assert resolution.validator.value == '"abc-123"'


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
        osm_module._resolve_auto_extract((7.4, 45.1, 7.9, 45.3), "Geofabrik")

    message = str(excinfo.value)
    assert ".osm.pbf.md5" in message  # the sidecar reason
    assert "HEAD" in message  # the fallback reason


def _patch_provider_index(
    monkeypatch: pytest.MonkeyPatch, geometries: dict[str, object]
) -> None:
    """Run the real osmfinder selection over an index of these extracts."""
    from osmfinder import OpenStreetMapExtract
    from osmfinder._typing import OsmExtractsIndex

    index = OsmExtractsIndex.from_extracts(
        [
            OpenStreetMapExtract(
                id=extract_id,
                name=extract_id,
                parent="index",
                url=f"https://x/{extract_id}.pbf",
                geometry=geometry,
            )
            for extract_id, geometry in geometries.items()
        ]
    )
    monkeypatch.setattr(
        "osmfinder.finder._get_index_for_sources", lambda _source: index
    )


@pytest.mark.unit
def test_resolve_auto_extract_rejects_partial_cover_and_takes_smallest_true_cover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """osmfinder's Monaco failure mode: its "smallest containing" pick covers a
    fraction of the AOI (39% observed), and the PBF then fails NetworkLoader's
    strict header-coverage gate. The resolver must distrust a pick whose index
    geometry does not cover the AOI and take the smallest same-source extract
    that truly does."""
    import httpx
    import shapely.geometry

    from ghsci.loaders.builtins import osm as osm_module

    aoi = (7.383, 43.498, 7.559, 43.771)
    _patch_provider_index(
        monkeypatch,
        {
            # Misses the AOI's west and north edges.
            "Geofabrik_monaco": shapely.geometry.box(7.409, 43.484, 7.596, 43.753),
            "Geofabrik_paca": shapely.geometry.box(4.1, 42.3, 7.8, 45.2),
            "Geofabrik_europe": shapely.geometry.box(-25.0, 34.0, 46.0, 72.0),
        },
    )
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *_a, **_k: httpx.Response(200, text="0" * 32 + "  paca.pbf"),
    )

    resolution = osm_module._resolve_auto_extract(aoi, "Geofabrik")

    # The smallest TRUE cover — not the partial pick, not the continent.
    assert resolution.extract_id == "Geofabrik_paca"
    assert resolution.validator.kind == "md5"


@pytest.mark.unit
def test_resolve_auto_extract_trusts_a_pick_that_covers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A covering pick resolves without a second lookup."""
    import httpx

    from ghsci.loaders.builtins import osm as osm_module

    lookups = _patch_extract_lookup(monkeypatch)
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *_a, **_k: httpx.Response(200, text="0" * 32 + "  x.pbf"),
    )

    resolution = osm_module._resolve_auto_extract((7.4, 45.1, 7.9, 45.3), "Geofabrik")

    assert resolution.extract_id == "Geofabrik_nord-ovest"
    assert len(lookups) == 1


@pytest.mark.unit
def test_resolve_auto_extract_raises_when_nothing_truly_covers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shapely.geometry

    from ghsci.loaders.builtins import osm as osm_module

    _patch_provider_index(
        monkeypatch, {"Geofabrik_half": shapely.geometry.box(0.0, 0.0, 0.5, 1.0)}
    )

    with pytest.raises(ValueError, match="no extract source covers"):
        osm_module._resolve_auto_extract((0.0, 0.0, 1.0, 1.0), "Geofabrik")


def _policy_resolve(
    tmp_path: Path,
    aoi: tuple[float, float, float, float],
) -> OsmExtractResolution:
    from ghsci.loaders.builtins import osm as osm_module

    return osm_module._resolve_auto_extract_for_policy(
        aoi,
        "Geofabrik",
        sidecar_timeout_seconds=1.0,
        cache_catalog_path=tmp_path / "global.sqlite",
        cache_enabled=True,
        source_update_mode="use_available",
    )


@pytest.mark.unit
def test_pinned_extract_that_covers_is_reused_without_resolving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders.builtins import osm as osm_module

    calls = 0

    def _fake_resolve(*_a: object, **_k: object) -> OsmExtractResolution:
        nonlocal calls
        calls += 1
        return OsmExtractResolution(
            extract_id="Geofabrik_paca",
            url="https://x/paca.pbf",
            validator=OsmUpstreamValidator(kind="md5", value="0" * 32),
            extract_bounds=(4.0, 42.0, 8.0, 45.5),
        )

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve)
    aoi = (7.383, 43.498, 7.559, 43.771)

    first = _policy_resolve(tmp_path, aoi)
    second = _policy_resolve(tmp_path, aoi)

    assert calls == 1
    assert first.extract_id == second.extract_id == "Geofabrik_paca"
    assert second.extract_bounds == (4.0, 42.0, 8.0, 45.5)


@pytest.mark.unit
def test_pinned_extract_that_cannot_cover_its_aoi_is_re_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Monaco dead-end: the OSM loader succeeded and pinned the country
    extract, network derive then failed on coverage — and use_available reused
    the bad pin on every later run, forever. A pin whose stored bounds cannot
    cover the AOI (or that predates bounds entirely) must repair through the
    resolver instead of being served."""
    from ghsci.loaders.builtins import osm as osm_module

    resolutions = [
        # What the old code pinned: no bounds recorded (legacy row).
        OsmExtractResolution(
            extract_id="Geofabrik_monaco",
            url="https://x/mc.pbf",
            validator=OsmUpstreamValidator(kind="md5", value="1" * 32),
            extract_bounds=None,
        ),
        # What the strict gate resolves today.
        OsmExtractResolution(
            extract_id="Geofabrik_paca",
            url="https://x/paca.pbf",
            validator=OsmUpstreamValidator(kind="md5", value="2" * 32),
            extract_bounds=(4.0, 42.0, 8.0, 45.5),
        ),
    ]
    calls = 0

    def _fake_resolve(*_a: object, **_k: object) -> OsmExtractResolution:
        nonlocal calls
        calls += 1
        return resolutions[min(calls - 1, len(resolutions) - 1)]

    monkeypatch.setattr(osm_module, "_resolve_auto_extract", _fake_resolve)
    aoi = (7.383, 43.498, 7.559, 43.771)

    first = _policy_resolve(tmp_path, aoi)  # pins the legacy, boundless row
    second = _policy_resolve(tmp_path, aoi)  # must distrust it and repair
    third = _policy_resolve(tmp_path, aoi)  # repaired pin now served

    assert (first.extract_id, second.extract_id) == (
        "Geofabrik_monaco",
        "Geofabrik_paca",
    )
    assert calls == 2
    assert third.extract_id == "Geofabrik_paca"


@pytest.mark.unit
def test_resolve_auto_extract_does_not_infer_md5_from_etag_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validator type comes from the response channel, never string shape."""
    import httpx

    from ghsci.loaders.builtins import osm as osm_module

    _patch_extract_lookup(monkeypatch)
    monkeypatch.setattr(
        httpx, "get", lambda *_a, **_k: httpx.Response(404, text="missing")
    )
    monkeypatch.setattr(
        httpx,
        "head",
        lambda *_a, **_k: httpx.Response(200, headers={"etag": "a" * 32}),
    )

    resolution = osm_module._resolve_auto_extract((7.4, 45.1, 7.9, 45.3), "Geofabrik")
    assert resolution.validator.kind == "etag"
    assert resolution.validator.value == "a" * 32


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


# ---- validate_prepared_osm_asset: warm path is metadata-only ----


def _asset_for(path: Path, content: bytes, sha: str) -> PreparedOsmAsset:
    from ghsci.loaders.builtins.osm_assets import PreparedOsmAsset

    return PreparedOsmAsset(
        path=path,
        content_sha256=sha,
        raw_content_sha256="a" * 64,
        requested_bounds=None,
        source_bounds=None,
        source_replication_timestamp=None,
        extractor_version="test",
        completeness_strategy="source_passthrough",
        input_bytes=len(content),
        output_bytes=len(content),
        seeded_nodes=None,
    )


def test_prepared_asset_warm_validation_is_metadata_only(tmp_path: Path) -> None:
    """Default validation checks existence + size + raw identity but does NOT
    stream the PBF: warm applies used to re-hash the same bytes twice per run
    (OSM loader + network loader), hidden inside derive_and_filter."""
    import hashlib

    from ghsci.loaders.builtins.osm_assets import validate_prepared_osm_asset

    content = b"pbf-bytes"
    good_sha = hashlib.sha256(content).hexdigest()
    path = tmp_path / "prepared.osm.pbf"
    path.write_bytes(content)

    asset = _asset_for(path, content, good_sha)
    validate_prepared_osm_asset(asset, raw_content_sha256=asset.raw_content_sha256)

    # Same-size corruption: invisible to the metadata checks (by design)…
    path.write_bytes(b"pbf-bytEs")
    validate_prepared_osm_asset(asset, raw_content_sha256=asset.raw_content_sha256)
    # …but caught by the deep check publication and the periodic cache
    # full-verify run.
    with pytest.raises(ValueError, match="checksum does not match"):
        validate_prepared_osm_asset(
            asset,
            raw_content_sha256=asset.raw_content_sha256,
            verify_content=True,
        )

    # Size drift stays a hard failure on every path.
    path.write_bytes(b"different-length")
    with pytest.raises(ValueError, match="size does not match"):
        validate_prepared_osm_asset(asset, raw_content_sha256=asset.raw_content_sha256)
