"""Tier 2 — population auto-fetch (WorldPop) helpers + cache/window path.

Network is mocked: the country download is monkeypatched to write a synthetic
raster, or a pre-placed ``_src`` file forces the cache path. The real end-to-end
download is exercised by the network-gated integration test.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from ghsci.loaders.builtins import _population_fetch as pf
from ghsci.loaders.builtins._population_fetch import (
    PopulationFetchSpec,
    _fetch_worldpop,
    alpha2_to_alpha3,
    bbox_key,
    fetch_population_raster,
    ghsl_tile_url,
    ghsl_tiles_for_bbox,
    nearest_ghsl_epoch,
    worldpop_url,
)
from tests._support.real_chain import write_population_raster

_AOI = (-15.5, 28.0, -15.3, 28.2)
# A synthetic country raster covering lon[-16,-14], lat[27,29] (contains _AOI).
_COUNTRY_KW = {"shape": (20, 20), "origin": (-16.0, 29.0), "pixel": 0.1}


# ---- pure helpers ---------------------------------------------------------


@pytest.mark.unit
def test_alpha2_to_alpha3_known() -> None:
    assert alpha2_to_alpha3("ES") == "ESP"
    assert alpha2_to_alpha3("au") == "AUS"  # case-insensitive
    assert alpha2_to_alpha3("MA") == "MAR"


@pytest.mark.unit
def test_alpha2_to_alpha3_unknown_raises() -> None:
    with pytest.raises(ValueError, match="unknown ISO"):
        alpha2_to_alpha3("ZZ")


@pytest.mark.unit
@pytest.mark.parametrize(
    "year,expected",
    [
        (2020, 2020),
        (2024, 2025),  # nearer 2025
        (2022, 2020),  # nearer 2020
        (2023, 2025),  # nearer 2025
        (2013, 2015),
        (1970, 1975),  # clamp low
        (2099, 2030),  # clamp high
        (1975, 1975),
        (2030, 2030),
    ],
)
def test_nearest_ghsl_epoch(year: int, expected: int) -> None:
    assert nearest_ghsl_epoch(year) == expected


@pytest.mark.unit
def test_bbox_key_stable_and_distinct() -> None:
    assert bbox_key(_AOI) == bbox_key((-15.5, 28.0, -15.3, 28.2))
    assert bbox_key(_AOI) != bbox_key((-15.0, 28.0, -14.0, 29.0))
    assert len(bbox_key(_AOI)) == 12


@pytest.mark.unit
def test_worldpop_url_templates() -> None:
    assert worldpop_url("constrained", "ESP", 2024) == (
        "https://data.worldpop.org/GIS/Population/Global_2015_2030/R2025A/"
        "2024/ESP/v1/100m/constrained/esp_pop_2024_CN_100m_R2025A_v1.tif"
    )
    assert worldpop_url("unconstrained", "ESP", 2020) == (
        "https://data.worldpop.org/GIS/Population/Global_2000_2020/"
        "2020/ESP/esp_ppp_2020_UNadj.tif"
    )


@pytest.mark.unit
def test_fetch_spec_defaults_and_strict() -> None:
    s = PopulationFetchSpec(provider="worldpop")
    assert s.variant == "constrained" and s.year is None and s.force_refetch is False
    with pytest.raises(Exception):  # noqa: B017 - pydantic ValidationError
        PopulationFetchSpec(provider="worldpop", bogus=1)  # type: ignore[call-arg]
    with pytest.raises(Exception):  # noqa: B017
        PopulationFetchSpec(provider="mars")  # type: ignore[arg-type]


# ---- WorldPop fetch (cache + window, no real network) ---------------------


@pytest.mark.unit
def test_fetch_worldpop_windows_cached_country_file(tmp_path: Path) -> None:
    """A pre-placed ``_src`` country file forces the cache path (no download)
    and produces a valid 4326 AOI clip; a second call is a cache hit."""
    import rasterio

    cache = tmp_path / "popcache"
    src = cache / "_src" / "worldpop_constrained_ESP_2024.tif"
    src.parent.mkdir(parents=True, exist_ok=True)
    write_population_raster(src, **_COUNTRY_KW)

    spec = PopulationFetchSpec(provider="worldpop", year=2024, variant="constrained")
    out = _fetch_worldpop(spec, "ESP", _AOI, cache)
    assert out.exists() and out.parent == cache
    with rasterio.open(out) as r:
        assert str(r.crs) == "EPSG:4326"
        assert r.width > 0 and r.height > 0
    assert _fetch_worldpop(spec, "ESP", _AOI, cache) == out  # cache hit


@pytest.mark.unit
def test_fetch_worldpop_downloads_when_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_download(url: str, dest: Path, *, timeout_s: float) -> None:
        calls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(dest, **_COUNTRY_KW)

    monkeypatch.setattr(pf, "_download_to_cache", fake_download)
    spec = PopulationFetchSpec(provider="worldpop", year=2024, variant="constrained")
    out = _fetch_worldpop(spec, "ESP", _AOI, tmp_path / "c")
    assert out.exists()
    assert len(calls) == 1 and "R2025A/2024/ESP" in calls[0]


@pytest.mark.unit
def test_fetch_worldpop_clamps_year_to_variant_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls: list[str] = []

    def fake_download(url: str, dest: Path, *, timeout_s: float) -> None:
        urls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(dest, **_COUNTRY_KW)

    monkeypatch.setattr(pf, "_download_to_cache", fake_download)
    # Unconstrained covers 2000-2020; a 2030 request clamps to 2020.
    spec = PopulationFetchSpec(provider="worldpop", year=2030, variant="unconstrained")
    out = _fetch_worldpop(spec, "ESP", _AOI, tmp_path / "c")
    assert "Global_2000_2020" in urls[0] and "2020" in urls[0]
    assert "2020" in out.name


@pytest.mark.unit
def test_fetch_worldpop_no_overlap_raises(tmp_path: Path) -> None:
    cache = tmp_path / "c"
    src = cache / "_src" / "worldpop_constrained_ESP_2024.tif"
    src.parent.mkdir(parents=True, exist_ok=True)
    write_population_raster(src, **_COUNTRY_KW)
    spec = PopulationFetchSpec(provider="worldpop", year=2024, variant="constrained")
    with pytest.raises(ValueError, match="does not overlap"):
        _fetch_worldpop(spec, "ESP", (10.0, 40.0, 11.0, 41.0), cache)


@pytest.mark.unit
def test_fetch_population_raster_worldpop_requires_country(tmp_path: Path) -> None:
    spec = PopulationFetchSpec(provider="worldpop", year=2024)
    with pytest.raises(ValueError, match="requires the project country"):
        fetch_population_raster(spec, _AOI, None, tmp_path)


# ---- GHSL fetch (tile math + mosaic/clip, no real network) ----------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "bbox,expected",
    [
        ((-15.47, 28.06, -15.37, 28.18), [(7, 17)]),  # Las Palmas — one tile
        ((-10.5, 28.06, -9.5, 28.18), [(7, 17), (7, 18)]),  # straddles lon -10.01
    ],
)
def test_ghsl_tiles_for_bbox(
    bbox: tuple[float, float, float, float], expected: list[tuple[int, int]]
) -> None:
    assert ghsl_tiles_for_bbox(bbox) == expected


@pytest.mark.unit
def test_ghsl_tile_url() -> None:
    assert ghsl_tile_url(2025, 7, 17) == (
        "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A/"
        "GHS_POP_E2025_GLOBE_R2023A_4326_3ss/V1-0/tiles/"
        "GHS_POP_E2025_GLOBE_R2023A_4326_3ss_V1_0_R7_C17.zip"
    )


def _fake_ghsl_tile(only: tuple[int, int] | None = (7, 17)):  # noqa: ANN202
    """A ``_download_extract_ghsl_tile`` stub: writes a synthetic tile for
    ``only`` (the land tile) and returns ``None`` for any other (ocean)."""

    def _impl(
        epoch: int, row: int, col: int, cache_dir: Path, timeout_s: float
    ) -> Path | None:
        if only is None or (row, col) != only:
            return None
        tif = cache_dir / "_src" / f"ghsl_E{epoch}_R{row}_C{col}.tif"
        tif.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(tif, **_COUNTRY_KW)
        return tif

    return _impl


@pytest.mark.unit
def test_fetch_ghsl_mosaics_and_clips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rasterio

    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile())
    spec = PopulationFetchSpec(provider="ghsl", year=2024)  # -> epoch 2025
    out = fetch_population_raster(spec, _AOI, None, tmp_path)  # GHSL ignores country
    assert out.exists() and "E2025" in out.name
    with rasterio.open(out) as r:
        assert str(r.crs) == "EPSG:4326" and r.width > 0


@pytest.mark.unit
def test_fetch_ghsl_skips_ocean_tiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only (7,17) is land; a straddling AOI also probes (7,18) which 404s.
    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile((7, 17)))
    spec = PopulationFetchSpec(provider="ghsl", year=2024)
    out = fetch_population_raster(spec, (-10.5, 28.06, -9.5, 28.18), None, tmp_path)
    assert out.exists()


@pytest.mark.unit
def test_fetch_ghsl_all_ocean_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile(only=None))
    spec = PopulationFetchSpec(provider="ghsl", year=2024)
    with pytest.raises(ValueError, match="no land tiles"):
        fetch_population_raster(spec, _AOI, None, tmp_path)


# ---- RasterGridLoader.resolve_runtime_params (Mode B hook) ----------------


@pytest.mark.unit
def test_resolve_runtime_params_noop_when_source_path_set() -> None:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    params = {"feature_type_id": "x", "source_path": "/tmp/r.tif"}
    assert RasterGridLoader.resolve_runtime_params(params, {}) == params


@pytest.mark.unit
def test_resolve_runtime_params_fetches_and_injects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shapely.geometry
    import shapely.wkb

    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    clip = tmp_path / "clip.tif"
    clip.write_bytes(b"fake-geotiff")

    seen: dict[str, object] = {}

    def fake_fetch(
        spec: PopulationFetchSpec,
        bbox: tuple[float, float, float, float],
        alpha2: str | None,
        cache_dir: Path,
    ) -> Path:
        seen["provider"] = spec.provider
        seen["alpha2"] = alpha2
        seen["bbox"] = bbox
        return clip

    monkeypatch.setattr(pf, "fetch_population_raster", fake_fetch)

    poly = shapely.geometry.box(*_AOI)
    feat = SimpleNamespace(
        source_record_ref=REGION_SOURCE_RECORD_REF,
        geometry_wkb_hex=shapely.wkb.dumps(poly).hex(),
    )
    region_result = SimpleNamespace(batch=SimpleNamespace(features=[feat]))

    params = {
        "feature_type_id": "x",
        "fetch": {"provider": "worldpop", "year": 2024, "variant": "constrained"},
        "fetch_cache_dir": str(tmp_path),
        "fetch_country_alpha2": "ES",
    }
    out = RasterGridLoader.resolve_runtime_params(params, {"region": region_result})
    assert out["source_path"] == str(clip)
    assert out["validate_as_cog"] is False
    assert seen["provider"] == "worldpop" and seen["alpha2"] == "ES"
    # AOI bbox derived from the unbuffered region polygon.
    assert tuple(round(c, 2) for c in seen["bbox"]) == _AOI  # type: ignore[union-attr]


@pytest.mark.unit
def test_resolve_runtime_params_requires_cache_dir(tmp_path: Path) -> None:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    params = {
        "feature_type_id": "x",
        "fetch": {"provider": "worldpop", "year": 2024},
        # no fetch_cache_dir
    }
    with pytest.raises(ValueError, match="fetch_cache_dir"):
        RasterGridLoader.resolve_runtime_params(params, {"region": object()})
