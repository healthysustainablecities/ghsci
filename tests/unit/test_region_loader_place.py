"""Tier 2 — RegionLoader ``kind="place"`` mode.

Covers the place-name geocoding strategy added in the geocoder integration:
the ``_consistent_kind`` validator branch, ``derive()`` with an injected fake
``GeocodingService`` (success, multipolygon, raw caching, provenance +
attribution, argument forwarding, error propagation), and the
``source_fingerprint`` request-identity behaviour.

The geocoder is faked via the module-level ``_make_geocoder`` seam, so these
tests run fully offline.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.wkb
from pydantic import ValidationError
from shapely.geometry import box

from ghsci.geocoding import GeocodingNotFound
from ghsci.loaders.builtins import region as region_module
from ghsci.loaders.builtins.region import RegionLoader, RegionLoaderParams
from ghsci.loaders.types import LoaderContext
from ghsci.roi import BoundsSpec, FileSpec, PlaceSpec
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from ghsci.testing import FakeGeocodingService, make_geocode_result


def _make_ctx(params_dict: dict[str, Any], tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params=params_dict,
        started_at=datetime.now(UTC),
    )


def _params(**place: Any) -> RegionLoaderParams:
    # ``buffer_m=0`` keeps these single-feature assertions pre-buffer: the loader
    # default is now the 1600 m legacy study_buffer, which would emit a second
    # ``project_region_buffered`` feature.
    return RegionLoaderParams(
        kind="place",
        feature_type_id=str(uuid4()),
        place=PlaceSpec(**place),
        buffer_m=0.0,
    )


def _inject(monkeypatch: pytest.MonkeyPatch, fake: FakeGeocodingService) -> None:
    monkeypatch.setattr(region_module, "_make_geocoder", lambda: fake)


# ---- validator ----------------------------------------------------


@pytest.mark.unit
def test_place_requires_place_field() -> None:
    with pytest.raises(ValidationError, match="requires the 'place' field"):
        RegionLoaderParams(kind="place", feature_type_id=str(uuid4()))


@pytest.mark.unit
def test_place_rejects_other_sources() -> None:
    with pytest.raises(ValidationError, match="rejects the 'bounds' field"):
        RegionLoaderParams(
            kind="place",
            feature_type_id=str(uuid4()),
            place=PlaceSpec(query="x"),
            bounds=BoundsSpec(bbox=(0.0, 0.0, 1.0, 1.0)),
        )
    with pytest.raises(ValidationError, match="rejects the 'file' field"):
        RegionLoaderParams(
            kind="place",
            feature_type_id=str(uuid4()),
            place=PlaceSpec(query="x"),
            file=FileSpec(path="/x.gpkg"),
        )


@pytest.mark.unit
def test_place_osm_pin_requires_both() -> None:
    with pytest.raises(ValidationError, match="osm pinning requires BOTH"):
        _params(query="x", osm_type="relation")


# ---- derive -------------------------------------------------------


@pytest.mark.unit
def test_make_geocoder_uses_shared_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGeocodingService()

    monkeypatch.setattr(
        "ghsci.geocoding.provider.region_geocoder_from_deployment",
        lambda: fake,
    )

    assert region_module._make_geocoder() is fake


@pytest.mark.unit
def test_derive_place_emits_region_feature(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeGeocodingService(make_geocode_result(display_name="Las Palmas, ES"))
    _inject(monkeypatch, fake)

    p = _params(query="Las Palmas de Gran Canaria", country_code="ES")
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})

    [feat] = batch.features
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.equals(box(0.0, 0.0, 1.0, 1.0))

    attrs = feat.attributes_json
    assert attrs["kind"] == "place"
    assert attrs["query"] == "Las Palmas de Gran Canaria"
    assert attrs["country_code"] == "ES"
    assert attrs["display_name"] == "Las Palmas, ES"
    assert attrs["attribution"] == "OpenStreetMap via Nominatim"
    assert attrs["license"] == "ODbL"
    assert attrs["osm_type"] == "relation"
    assert attrs["osm_id"] == 123

    # The query + disambiguators are forwarded to the geocoder.
    assert fake.calls == [
        {
            "query": "Las Palmas de Gran Canaria",
            "country_code": "ES",
            "which_result": None,
            "osm_type": None,
            "osm_id": None,
        }
    ]


@pytest.mark.unit
def test_derive_place_caches_raw_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = make_geocode_result()
    _inject(monkeypatch, FakeGeocodingService(result))
    ctx = _make_ctx(_params(query="Paris").model_dump(), tmp_path)

    RegionLoader().derive(ctx, upstreams={})

    cached = list(ctx.raw_dir.rglob("response.json"))
    assert len(cached) == 1, "raw geocoder response must be cached in the Raw zone"
    assert cached[0].read_bytes() == result.raw_bytes


@pytest.mark.unit
def test_derive_place_without_raw_response_skips_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = make_geocode_result()
    result = result.model_copy(update={"raw_bytes": None})
    _inject(monkeypatch, FakeGeocodingService(result))
    ctx = _make_ctx(_params(query="Paris").model_dump(), tmp_path)

    RegionLoader().derive(ctx, upstreams={})

    assert list(ctx.raw_dir.rglob("response.json")) == []


@pytest.mark.unit
def test_derive_place_multipolygon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    multi = {
        "type": "MultiPolygon",
        "coordinates": [
            [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]],
            [[[2.0, 2.0], [3.0, 2.0], [3.0, 3.0], [2.0, 3.0], [2.0, 2.0]]],
        ],
    }
    _inject(
        monkeypatch,
        FakeGeocodingService(make_geocode_result(geojson_geometry=multi)),
    )
    ctx = _make_ctx(_params(query="Two islands").model_dump(), tmp_path)
    batch = RegionLoader().derive(ctx, upstreams={})
    [feat] = batch.features
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geom.geom_type == "MultiPolygon"
    assert abs(geom.area - 2.0) < 1e-9


@pytest.mark.unit
def test_derive_place_propagates_geocoding_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _inject(
        monkeypatch,
        FakeGeocodingService(error=GeocodingNotFound("no areal boundary")),
    )
    ctx = _make_ctx(_params(query="Nowhere").model_dump(), tmp_path)
    with pytest.raises(GeocodingNotFound, match="no areal boundary"):
        RegionLoader().derive(ctx, upstreams={})


@pytest.mark.unit
def test_derive_place_rejects_invalid_lonlat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    invalid = {
        "type": "Polygon",
        "coordinates": [
            [
                [400000, 5000000],
                [401000, 5000000],
                [401000, 5001000],
                [400000, 5001000],
                [400000, 5000000],
            ]
        ],
    }
    _inject(
        monkeypatch,
        FakeGeocodingService(make_geocode_result(geojson_geometry=invalid)),
    )
    ctx = _make_ctx(_params(query="Projected").model_dump(), tmp_path)
    with pytest.raises(ValueError, match="outside valid lon/lat ranges"):
        RegionLoader().derive(ctx, upstreams={})


@pytest.mark.unit
def test_derive_place_forwards_osm_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeGeocodingService()
    _inject(monkeypatch, fake)
    p = _params(query="pinned", osm_type="relation", osm_id=6543210)
    ctx = _make_ctx(p.model_dump(), tmp_path)
    RegionLoader().derive(ctx, upstreams={})
    assert fake.calls[0]["osm_type"] == "relation"
    assert fake.calls[0]["osm_id"] == 6543210


# ---- source_fingerprint -------------------------------------------


@pytest.mark.unit
def test_fingerprint_place_stable_and_query_sensitive() -> None:
    fp = RegionLoader.source_fingerprint
    base = _params(query="Las Palmas").model_dump(mode="json")
    assert fp(base) == fp(base)  # stable

    other = _params(query="Madrid").model_dump(mode="json")
    assert fp(base) != fp(other)


@pytest.mark.unit
def test_fingerprint_place_sensitive_to_disambiguators() -> None:
    fp = RegionLoader.source_fingerprint
    base = _params(query="Springfield").model_dump(mode="json")
    with_country = _params(query="Springfield", country_code="US").model_dump(
        mode="json"
    )
    with_which = _params(query="Springfield", which_result=2).model_dump(mode="json")
    with_pin = _params(query="Springfield", osm_type="relation", osm_id=42).model_dump(
        mode="json"
    )

    keys = {fp(base), fp(with_country), fp(with_which), fp(with_pin)}
    assert len(keys) == 4  # every disambiguator perturbs the key
