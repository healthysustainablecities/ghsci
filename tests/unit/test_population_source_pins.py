"""The population file is one pinned source: the runner keeps which copy of it a
project reads, and a refetch that serves other bytes is refused by name."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import shapely.geometry
import shapely.wkb

from ghsci.loaders.builtins import _population_fetch as pf
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.loaders.pins import SourcePinUnavailable
from tests.unit.test_population_fetch import _AOI, _fake_ghsl_tile

pytestmark = pytest.mark.unit


def _region(aoi: tuple[float, float, float, float] = _AOI) -> dict[str, Any]:
    feat = SimpleNamespace(
        source_record_ref=REGION_SOURCE_RECORD_REF,
        geometry_wkb_hex=shapely.wkb.dumps(shapely.geometry.box(*aoi)).hex(),
        attributes_json={"country_code": "ES"},
    )
    return {"region": SimpleNamespace(batch=SimpleNamespace(features=[feat]))}


def _fetch_params(cache: Path) -> dict[str, Any]:
    return {
        "feature_type_id": "x",
        "fetch": {"provider": "ghsl", "year": 2024},
        "fetch_cache_dir": str(cache),
    }


def _resolve(params: dict[str, Any], pinned: Any = None) -> Any:
    return RasterGridLoader.resolve_source_with_context(
        params,
        cache_catalog_path=None,
        cache_enabled=True,
        source_update_mode="use_available",
        pinned=pinned or {},
    )


def test_population_is_pinned_by_its_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One unnamed part: a fetch is keyed by what it asks for (product + area),
    an upload by its bytes; either way its identity is the file's SHA-256."""
    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile())
    params = RasterGridLoader.resolve_runtime_params(
        _fetch_params(tmp_path / "cache"), _region()
    )
    (part,) = RasterGridLoader.source_selector(params)
    assert part == ""
    resolved = _resolve(params)
    digest = hashlib.sha256(Path(params["source_path"]).read_bytes()).hexdigest()
    source = resolved[""]
    assert source.source_key == RasterGridLoader.source_selector(params)[""]
    assert source.identity_sha256 == source.content_sha256 == digest
    assert source.metadata["dataset_id"] == "ghsl_ghs_pop_r2023a"
    assert source.metadata["replaced_in_place"] is False
    assert isinstance(source.metadata["url"], str)

    # Another area is another source; the same request keys the same.
    other = RasterGridLoader.source_selector(
        {**params, "fetch_request": {**params["fetch_request"], "bbox": [0, 0, 1, 1]}}
    )
    assert other[""] != source.source_key

    upload = tmp_path / "pop.tif"
    upload.write_bytes(b"II*-upload")
    up = {"feature_type_id": "x", "source_path": str(upload)}
    udigest = hashlib.sha256(b"II*-upload").hexdigest()
    (selector,) = RasterGridLoader.source_selector(up).values()
    assert selector != udigest
    got = _resolve(up)[""]
    assert got.source_key == selector
    assert got.identity_sha256 == got.content_sha256 == udigest


def test_selector_is_known_before_anything_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The orchestrator finds the pin from the planned params: nothing is fetched."""

    def never(*a: Any, **k: Any) -> None:
        pytest.fail("downloaded before the pin was known")

    monkeypatch.setattr(pf, "fetch_population_raster", never)
    planned = RasterGridLoader.source_selector_params(
        _fetch_params(tmp_path / "cache"), _region()
    )
    assert RasterGridLoader.source_selector(planned)[""]


def test_refetched_population_must_match_its_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pinned, then the cache is cleared and the service serves other bytes: the
    prefetch refuses by name and keeps no copy; the same bytes are accepted."""
    import shutil

    cache = tmp_path / "cache"
    params = _fetch_params(cache)
    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile())
    run = RasterGridLoader.resolve_runtime_params(params, _region())
    pinned = _resolve(run)
    shutil.rmtree(cache)

    shifted = (_AOI[0], _AOI[1], _AOI[2] + 0.02, _AOI[3])
    monkeypatch.setattr(
        pf, "_download_extract_ghsl_tile", _fake_ghsl_tile(bbox=shifted)
    )
    with pytest.raises(SourcePinUnavailable) as err:
        RasterGridLoader.prefetch_source(params, _region(), pinned=pinned)
    assert err.value.dataset == "Population"
    assert err.value.error_code == "source_pin_unavailable"
    assert not list(cache.rglob("*.tif"))

    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile())
    RasterGridLoader.prefetch_source(params, _region(), pinned=pinned)
    assert len(list(cache.rglob("*.tif"))) == 1

    # The loader's own look at a copy that is not the pin fails alone, by name.
    other = {**run, "source_path": str(next(cache.rglob("*.tif")))}
    Path(other["source_path"]).write_bytes(b"not the pin")
    with pytest.raises(SourcePinUnavailable) as loader:
        _resolve(other, pinned)
    assert loader.value.dataset == "Population"


def test_a_fetch_revision_bump_is_a_new_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pin is on the clip's bytes, which a revision of the fetch can change: a
    bump names another source (resolved fresh, pinned anew), never a pinned file
    that no longer matches."""
    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile())
    params = RasterGridLoader.resolve_runtime_params(
        _fetch_params(tmp_path / "cache"), _region()
    )
    before = RasterGridLoader.source_selector(params)
    pinned = _resolve(params)
    monkeypatch.setattr(pf, "_FETCH_REVISION", {**pf._FETCH_REVISION, "ghsl": 99})
    after = RasterGridLoader.source_selector(params)
    assert after != before
    # A pin is found by selector: the old one is not this source's.
    assert pinned[""].source_key != after[""]
    Path(params["source_path"]).write_bytes(b"rebuilt by the new revision")
    assert (
        _resolve(params)[""].identity_sha256
        == hashlib.sha256(b"rebuilt by the new revision").hexdigest()
    )
