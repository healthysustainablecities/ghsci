"""Tier 2 — RegionLoader ``kind="place"`` mode.

Covers the place-name geocoding strategy added in the geocoder integration:
the ``_consistent_kind`` validator branch, ``derive()`` with an injected fake
``GeocodingService`` (success, raw caching, provenance + attribution,
argument forwarding), and the
``source_fingerprint`` request-identity behaviour.

The geocoder is faked via the module-level ``_make_geocoder`` seam, so these
tests run fully offline.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.wkb
from pydantic import ValidationError
from shapely.geometry import box

from ghsci.loaders.builtins import region as region_module
from ghsci.loaders.builtins.region import RegionLoader, RegionLoaderParams
from ghsci.roi import PlaceSpec
from ghsci.testing import FakeGeocodingService, make_geocode_result
from tests.unit.test_region_loader_unit import _make_ctx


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
    result = make_geocode_result(display_name="Las Palmas, ES")
    fake = FakeGeocodingService(result)
    _inject(monkeypatch, fake)

    p = _params(
        query="Las Palmas de Gran Canaria",
        country_code="ES",
        osm_type="relation",
        osm_id=123,
    )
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
            "osm_type": "relation",
            "osm_id": 123,
        }
    ]

    # The raw geocoder response is kept in the Raw zone.
    [cached] = ctx.raw_dir.rglob("response.json")
    assert cached.read_bytes() == result.raw_bytes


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


# ---- source_fingerprint -------------------------------------------


@pytest.mark.unit
def test_fingerprint_place_is_stable_and_sensitive_to_query_and_disambiguators() -> (
    None
):
    fp = RegionLoader.source_fingerprint
    base = _params(query="Springfield").model_dump(mode="json")
    assert fp(base) == fp(base)
    other = _params(query="Madrid").model_dump(mode="json")
    with_country = _params(query="Springfield", country_code="US").model_dump(
        mode="json"
    )
    with_which = _params(query="Springfield", which_result=2).model_dump(mode="json")
    with_pin = _params(query="Springfield", osm_type="relation", osm_id=42).model_dump(
        mode="json"
    )

    keys = {fp(p) for p in (base, other, with_country, with_which, with_pin)}
    assert len(keys) == 5  # the query and every disambiguator perturb the key
