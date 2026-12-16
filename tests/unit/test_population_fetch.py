"""Tier 2 — population auto-fetch (WorldPop) helpers + cache/window path.

Network is mocked: the country download is monkeypatched to write a synthetic
raster, or a pre-placed ``_src`` file forces the cache path. The real end-to-end
download is exercised by the network-gated integration test.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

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


def _wp(spec, iso3, bbox, cache):  # noqa: ANN001, ANN202 - thin call shim
    """`_fetch_worldpop` with the catalog unbound (the filesystem fallback)."""
    return _fetch_worldpop(
        spec, [iso3], bbox, cache, cache_catalog_path=None, cache_enabled=True
    )


@pytest.mark.unit
def test_fetch_worldpop_windows_cached_country_file(tmp_path: Path) -> None:
    """A pre-placed country-source artifact forces the cache path (no
    download) and produces a valid 4326 AOI clip; a second call is a hit."""
    import rasterio

    from ghsci.loaders._artifact_cache import fingerprint

    cache = tmp_path / "popcache"
    src_key = fingerprint("population_worldpop_src", "constrained", "ESP", 2024)
    src = cache / "src" / src_key / "worldpop_constrained_ESP_2024.tif"
    src.parent.mkdir(parents=True, exist_ok=True)
    write_population_raster(src, **_COUNTRY_KW)

    spec = PopulationFetchSpec(provider="worldpop", year=2024, variant="constrained")
    out = _wp(spec, "ESP", _AOI, cache)
    assert out.exists() and out.is_relative_to(cache / "clip")
    with rasterio.open(out) as r:
        assert str(r.crs) == "EPSG:4326"
        assert r.width > 0 and r.height > 0
    assert _wp(spec, "ESP", _AOI, cache) == out  # cache hit


@pytest.mark.unit
def test_fetch_worldpop_downloads_when_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_download(url: str, dest: Path, **_kw: object) -> None:
        calls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(dest, **_COUNTRY_KW)

    monkeypatch.setattr(pf, "download_to_file", fake_download)
    spec = PopulationFetchSpec(provider="worldpop", year=2024, variant="constrained")
    out = _wp(spec, "ESP", _AOI, tmp_path / "c")
    assert out.exists()
    assert len(calls) == 1 and "R2025A/2024/ESP" in calls[0]


@pytest.mark.unit
def test_fetch_worldpop_clamps_year_to_variant_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls: list[str] = []

    def fake_download(url: str, dest: Path, **_kw: object) -> None:
        urls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(dest, **_COUNTRY_KW)

    monkeypatch.setattr(pf, "download_to_file", fake_download)
    # Unconstrained covers 2000-2020; a 2030 request clamps to 2020.
    spec = PopulationFetchSpec(provider="worldpop", year=2030, variant="unconstrained")
    out = _wp(spec, "ESP", _AOI, tmp_path / "c")
    assert "Global_2000_2020" in urls[0] and "2020" in urls[0]
    assert "2020" in out.name


@pytest.mark.unit
def test_fetch_worldpop_no_overlap_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_download(url: str, dest: Path, **_kw: object) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(dest, **_COUNTRY_KW)

    monkeypatch.setattr(pf, "download_to_file", fake_download)
    spec = PopulationFetchSpec(provider="worldpop", year=2024, variant="constrained")
    with pytest.raises(ValueError, match="do not overlap the project AOI"):
        _wp(spec, "ESP", (10.0, 40.0, 11.0, 41.0), tmp_path / "c")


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
        ((-15.47, 28.06, -15.37, 28.18), [(6, 17)]),  # Las Palmas — one tile
        # Straddles the C17|C18 edge (x = -1,041,000 m; lon -11.23 at lat 28.1).
        ((-11.3, 28.06, -11.15, 28.18), [(6, 17), (6, 18)]),
        # Straddles the R6|R7 edge too (y = 3,000,000 m): rows run north to south.
        ((-11.1, 24.5, -10.9, 24.6), [(6, 17), (6, 18), (7, 17), (7, 18)]),
    ],
)
def test_ghsl_tiles_for_bbox(
    bbox: tuple[float, float, float, float], expected: list[tuple[int, int]]
) -> None:
    assert ghsl_tiles_for_bbox(bbox) == expected


@pytest.mark.unit
def test_ghsl_tiles_for_bbox_skips_a_tile_the_snapped_edge_only_touches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Exactly R6_C17: its east and south edges are tile boundaries, and the
    # tiles beyond them hold none of these pixels.
    r6_c17 = (-2_041_000.0, 3_000_000.0, -1_041_000.0, 4_000_000.0)
    monkeypatch.setattr(pf, "ghsl_bounds", lambda bbox: r6_c17)
    assert ghsl_tiles_for_bbox(_AOI) == [(6, 17)]


@pytest.mark.unit
def test_ghsl_bounds_snap_outward_and_follow_curved_meridians() -> None:
    from pyproj import Transformer

    to_grid = Transformer.from_crs("EPSG:4326", "ESRI:54009", always_xy=True)
    bounds = pf.ghsl_bounds((10.0, -3.0, 11.0, 3.0))
    assert all(v % 100 == 0 for v in bounds)
    # Meridians bulge outward at the equator: the east edge's widest point is at
    # lat 0, ~930 m beyond its corners, so corners alone would cut that strip.
    assert to_grid.transform(11.0, 3.0)[0] < bounds[2] - 900
    assert bounds[2] >= to_grid.transform(11.0, 0.0)[0]


@pytest.mark.unit
def test_ghsl_tile_url() -> None:
    assert ghsl_tile_url(2025, 6, 17) == (
        "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A/"
        "GHS_POP_E2025_GLOBE_R2023A_54009_100/V1-0/tiles/"
        "GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R6_C17.zip"
    )


def _write_ghsl_tile(
    path: Path, row: int, col: int, bbox: tuple[float, float, float, float] = _AOI
) -> Path:
    """A synthetic tile on the real GHSL grid (ESRI:54009, 100 m): the part of
    tile ``(row, col)`` covering ``bbox`` plus a 1 km margin — a whole tile is
    10,000 px square. Every pixel value is distinct."""
    tile_w = pf._GHSL_GRID_X0 + (col - 1) * pf._GHSL_TILE_M
    tile_n = pf._GHSL_GRID_Y0 - (row - 1) * pf._GHSL_TILE_M
    min_x, min_y, max_x, max_y = pf.ghsl_bounds(bbox)
    west, north = max(tile_w, min_x - 1000), min(tile_n, max_y + 1000)
    east = min(tile_w + pf._GHSL_TILE_M, max_x + 1000)
    south = max(tile_n - pf._GHSL_TILE_M, min_y - 1000)
    shape = (round((north - south) / 100), round((east - west) / 100))
    return write_population_raster(
        path, shape=shape, origin=(west, north), pixel=100.0, crs="ESRI:54009"
    )


def _fake_ghsl_tile(
    only: tuple[int, int] | None = (6, 17),
    bbox: tuple[float, float, float, float] = _AOI,
):  # noqa: ANN202
    """A ``_download_extract_ghsl_tile`` stub: writes a synthetic tile for
    ``only`` (the land tile) and returns ``None`` for any other (ocean)."""

    def _impl(
        epoch: int,
        row: int,
        col: int,
        tile_dir: Path,
        timeout_s: float,
    ) -> Path | None:
        if only is None or (row, col) != only:
            return None
        tile_dir.mkdir(parents=True, exist_ok=True)
        return _write_ghsl_tile(
            tile_dir / f"ghsl_E{epoch}_R{row}_C{col}.tif", row, col, bbox
        )

    return _impl


def _write_fake_ghsl_zip(zip_path: Path, tif_bytes: bytes = b"tif-bytes") -> None:
    """A minimal GHSL tile zip: one ``.tif`` member with the given bytes."""
    import zipfile

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("tile.tif", tif_bytes)


@pytest.mark.unit
def test_fetch_ghsl_clips_the_native_grid_without_resampling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clip is a window of the tile: same CRS and 100 m pixels, edges on the
    Standard grid, every value copied."""
    import numpy as np
    import rasterio

    from ghsci.loaders.builtins._grid_registry import G1_MOLLWEIDE_100M

    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile())
    spec = PopulationFetchSpec(provider="ghsl", year=2024)  # -> epoch 2025
    out = fetch_population_raster(spec, _AOI, None, tmp_path)  # GHSL ignores country
    assert out.exists() and "E2025" in out.name
    tile = _write_ghsl_tile(tmp_path / "tile.tif", 6, 17)
    with rasterio.open(out) as clip, rasterio.open(tile) as src:
        assert clip.crs == src.crs and clip.res == (100.0, 100.0)
        assert tuple(clip.bounds) == pf.ghsl_bounds(_AOI)
        assert G1_MOLLWEIDE_100M.congruence(clip.crs, clip.transform).ok
        row0 = round((src.bounds.top - clip.bounds.top) / 100)
        col0 = round((clip.bounds.left - src.bounds.left) / 100)
        window = src.read(1)[row0 : row0 + clip.height, col0 : col0 + clip.width]
        assert np.array_equal(clip.read(1), window)


@pytest.mark.unit
def test_ghsl_tiles_for_bbox_leaves_out_ocean_slots() -> None:
    """Only 375 of the 648 slots hold data. The ocean ones do not exist, so they are
    not requested at all (they used to be probed and their 404 read as "ocean")."""
    assert not pf.ghsl_tile_exists(6, 16)  # open Atlantic, west of the Canaries
    # The same bbox reaches the ocean slot and the island's: only the island's is asked for.
    assert ghsl_tiles_for_bbox((-17.9, 28.0, -15.4, 28.2)) == [(6, 17)]
    assert ghsl_tiles_for_bbox((-30.0, 28.0, -29.9, 28.1)) == []
    # Outside the 18 x 36 grid nothing exists.
    assert not any(
        pf.ghsl_tile_exists(r, c) for r, c in ((0, 5), (19, 5), (5, 0), (5, 37))
    )


@pytest.mark.unit
def test_fetch_ghsl_asks_only_for_tiles_that_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[int, int]] = []
    land = _fake_ghsl_tile((6, 17), (-17.9, 28.0, -15.4, 28.2))

    def recording(
        epoch: int, row: int, col: int, tile_dir: Path, timeout_s: float
    ) -> Path:
        asked.append((row, col))
        tif = land(epoch, row, col, tile_dir, timeout_s)
        assert tif is not None
        return tif

    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", recording)
    spec = PopulationFetchSpec(provider="ghsl", year=2024)
    out = fetch_population_raster(spec, (-17.9, 28.0, -15.4, 28.2), None, tmp_path)

    assert asked == [(6, 17)] and out.exists()


@pytest.mark.unit
def test_a_tile_that_should_exist_but_is_missing_is_an_error_not_ocean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404 on a slot of the grid that holds data used to read as "ocean": the
    quadrant became NoData, then zero people, and the clip was cached."""

    def missing(
        epoch: int, row: int, col: int, tile_dir: Path, timeout_s: float
    ) -> Path:
        raise RuntimeError(f"GHSL tile R{row}_C{col} failed: HTTP 404")

    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", missing)
    spec = PopulationFetchSpec(provider="ghsl", year=2024)

    with pytest.raises(RuntimeError, match="R6_C17 failed: HTTP 404"):
        fetch_population_raster(spec, _AOI, None, tmp_path)
    assert not list(tmp_path.rglob("ghsl_E*.tif")), "nothing may be published"


@pytest.mark.unit
def test_a_region_needing_too_many_tiles_fails_before_any_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Europe-wide is 12 tiles of 1,000 km: the mosaic alone would be gigabytes,
    for a region the lattice (500,000 cells) cannot analyse anyway."""

    def never(*_a: object, **_kw: object) -> Path:
        raise AssertionError("must not download")

    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", never)
    spec = PopulationFetchSpec(provider="ghsl", year=2024)

    with pytest.raises(ValueError, match=r"needs 12 GHSL tiles"):
        fetch_population_raster(spec, (-10.0, 36.0, 30.0, 60.0), None, tmp_path)


@pytest.mark.unit
def test_ghsl_tile_already_extracted_in_tile_dir_skips_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Within one clip build's staging, an already-extracted tile is reused —
    tiles no longer persist ACROSS builds (they were the unbudgeted bytes; the
    clip artifact is the durable, catalogued product now)."""
    calls: list[str] = []
    monkeypatch.setattr(
        pf, "download_to_file", lambda url, *a, **k: calls.append(url) or True
    )
    tif = tmp_path / "ghsl_E2025_R6_C17.tif"
    tif.write_bytes(b"cached")

    out = pf._download_extract_ghsl_tile(2025, 6, 17, tmp_path, 60.0)
    assert out == tif and tif.read_bytes() == b"cached"
    assert calls == []


@pytest.mark.unit
def test_fetch_ghsl_force_refetch_rebuilds_the_clip_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``force_refetch`` forces a clip REBUILD (tiles re-download into fresh
    staging); without it a second call is a pure cache hit."""
    builds: list[int] = []
    land = _fake_ghsl_tile()

    def counting_tile(
        epoch: int, row: int, col: int, tile_dir: Path, timeout_s: float
    ) -> Path | None:
        tif = land(epoch, row, col, tile_dir, timeout_s)
        if tif is not None:
            builds.append(1)
        return tif

    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", counting_tile)
    spec = PopulationFetchSpec(provider="ghsl", year=2024)
    first = fetch_population_raster(spec, _AOI, None, tmp_path)
    again = fetch_population_raster(spec, _AOI, None, tmp_path)
    assert first == again and len(builds) == 1  # warm: no tile downloads

    forced = spec.model_copy(update={"force_refetch": True})
    fetch_population_raster(forced, _AOI, None, tmp_path)
    assert len(builds) == 2  # forced: staging rebuilt, tiles re-fetched


@pytest.mark.unit
def test_ghsl_tile_extract_failure_leaves_no_part_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the tif extraction fails mid-way (e.g. the atomic rename), the
    ``.part`` temp must be cleaned up — same try/finally discipline as every
    other writer in the module."""
    _write_fake_ghsl_zip(tmp_path / "ghsl_E2025_R6_C17.zip")

    def boom(self: Path, target: Path) -> Path:
        raise OSError("simulated rename failure")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError, match="simulated rename failure"):
        pf._download_extract_ghsl_tile(2025, 6, 17, tmp_path, 60.0)
    assert not list(tmp_path.glob("*.part*"))
    assert not (tmp_path / "ghsl_E2025_R6_C17.tif").exists()


@pytest.mark.unit
def testdownload_to_file_happy_path_writes_file(tmp_path: Path) -> None:
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"payload")

    dest = tmp_path / "file.tif"
    pf.download_to_file(
        "https://example.org/x.tif",
        dest,
        timeout_s=600.0,
        transport=httpx.MockTransport(handler),
    )
    assert dest.read_bytes() == b"payload"
    # File is atomically renamed from .part; the .part temp must not linger.
    assert not list(dest.parent.glob("*.part*"))


@pytest.mark.unit
def test_fetch_worldpop_concurrent_callers_download_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prefetch thread + loader racing the same raster must collapse to one
    download (single_flight): the loser blocks, then hits the cache."""
    import threading

    download_calls = 0

    def fake_download(url: str, dest: Path, **_kwargs: object) -> bool:
        nonlocal download_calls
        download_calls += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(dest, shape=(2, 2))  # a download must be a raster
        return True

    def fake_clip(src: Path, bbox: object, clip: Path) -> None:
        clip.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(clip, shape=(2, 2))

    monkeypatch.setattr(pf, "download_to_file", fake_download)
    monkeypatch.setattr(pf, "_window_clip_to_4326", fake_clip)

    spec = pf.PopulationFetchSpec(provider="worldpop", year=2020)
    results: list[Path] = []

    def fetch() -> None:
        results.append(
            pf._fetch_worldpop(
                spec,
                ["ITA"],
                (7.0, 45.0, 8.0, 45.5),
                tmp_path,
                cache_catalog_path=None,
                cache_enabled=True,
            )
        )

    threads = [threading.Thread(target=fetch) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert download_calls == 1
    assert len(results) == 2
    assert results[0] == results[1]


@pytest.mark.unit
def testdownload_to_file_attributes_fetch_phase_and_bytes(tmp_path: Path) -> None:
    """A bound task recorder gets the transfer attributed as the top-level
    ``fetch_raw`` phase plus a ``bytes_downloaded`` counter."""
    import httpx

    from ghsci.performance import TaskPerformanceRecorder, bind_task_performance

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"payload")

    recorder = TaskPerformanceRecorder()
    dest = tmp_path / "file.tif"
    with bind_task_performance(recorder):
        pf.download_to_file(
            "https://example.org/x.tif",
            dest,
            timeout_s=600.0,
            transport=httpx.MockTransport(handler),
        )
    metrics = recorder.snapshot()
    assert metrics.phases["fetch_raw"] >= 0
    assert metrics.counters["bytes_downloaded"] == len(b"payload")


@pytest.mark.unit
def testdownload_to_file_404_raises_and_leaves_nothing(tmp_path: Path) -> None:
    """A missing file is an error naming the URL. (It used to be swallowed for the
    sparse GHSL grid; tiles are now requested only where they exist.)"""
    import httpx

    dest = tmp_path / "gone.tif"
    with pytest.raises(RuntimeError, match=r"HTTP 404 for https://example.org/gone"):
        pf.download_to_file(
            "https://example.org/gone",
            dest,
            timeout_s=600.0,
            transport=httpx.MockTransport(lambda request: httpx.Response(404)),
        )
    assert not dest.exists()
    assert not list(tmp_path.glob("*.part*"))


@pytest.mark.unit
def testdownload_to_file_follows_redirects(tmp_path: Path) -> None:
    """WorldPop / GHSL 30x-redirect to the actual file — follow_redirects must
    be on the Client."""
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(
                302, headers={"Location": "https://example.org/final.tif"}
            )
        return httpx.Response(200, content=b"redirected-payload")

    dest = tmp_path / "file.tif"
    pf.download_to_file(
        "https://example.org/start",
        dest,
        timeout_s=600.0,
        transport=httpx.MockTransport(handler),
    )
    assert dest.read_bytes() == b"redirected-payload"


@pytest.mark.unit
def testdownload_to_file_default_transport_retries_connect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The production default transport retries connection failures
    (``HTTPTransport(retries=3)``) and the Client gets the split connect/read
    timeout (a scalar would make a dead host take the full 600 s to fail)."""
    import httpx

    captured: dict[str, object] = {}
    real_client_init = httpx.Client.__init__

    def spy_init(self: httpx.Client, **kwargs: object) -> None:  # noqa: ANN001
        captured["timeout"] = kwargs.get("timeout")
        captured["follow_redirects"] = kwargs.get("follow_redirects")
        real_client_init(self, **kwargs)

    def fake_http_transport(**kwargs: object) -> httpx.MockTransport:
        captured["retries"] = kwargs.get("retries")
        return httpx.MockTransport(lambda req: httpx.Response(200, content=b"x"))

    monkeypatch.setattr(httpx, "HTTPTransport", fake_http_transport)
    monkeypatch.setattr(httpx.Client, "__init__", spy_init)

    dest = tmp_path / "file.tif"
    pf.download_to_file("https://example.org/x.tif", dest, timeout_s=600.0)
    assert dest.read_bytes() == b"x"
    assert captured["retries"] == 3
    assert captured["follow_redirects"] is True
    timeout = captured["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.connect == 30.0
    assert timeout.read == 600.0


@pytest.mark.unit
def test_fetch_ghsl_all_ocean_raises(tmp_path: Path) -> None:
    spec = PopulationFetchSpec(provider="ghsl", year=2024)
    with pytest.raises(ValueError, match="no land tiles"):
        fetch_population_raster(spec, (-30.0, 28.0, -29.9, 28.1), None, tmp_path)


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
        **_kw: object,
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
        attributes_json={"country_code": "ES"},
    )
    region_result = SimpleNamespace(batch=SimpleNamespace(features=[feat]))

    params = {
        "feature_type_id": "x",
        "fetch": {"provider": "worldpop", "year": 2024, "variant": "constrained"},
        "fetch_cache_dir": str(tmp_path),
    }
    out = RasterGridLoader.resolve_runtime_params(params, {"region": region_result})
    assert out["source_path"] == str(clip)
    assert out["validate_as_cog"] is False
    assert seen["provider"] == "worldpop" and seen["alpha2"] == "ES"
    # AOI bbox derived from the unbuffered region polygon.
    assert tuple(round(c, 2) for c in seen["bbox"]) == _AOI  # type: ignore[union-attr]


@pytest.mark.unit
def test_resolve_runtime_params_fetches_buffered_bbox_when_requested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shapely.geometry
    import shapely.wkb

    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import (
        REGION_BUFFERED_SOURCE_RECORD_REF,
        REGION_SOURCE_RECORD_REF,
    )

    clip = tmp_path / "clip.tif"
    clip.write_bytes(b"fake-geotiff")
    buffered_bbox = (_AOI[0] - 1, _AOI[1] - 1, _AOI[2] + 1, _AOI[3] + 1)
    seen: dict[str, object] = {}

    def fake_fetch(
        spec: PopulationFetchSpec,
        bbox: tuple[float, float, float, float],
        alpha2: str | None,
        cache_dir: Path,
        **_kw: object,
    ) -> Path:
        seen["bbox"] = bbox
        return clip

    monkeypatch.setattr(pf, "fetch_population_raster", fake_fetch)

    features = [
        SimpleNamespace(
            source_record_ref=REGION_SOURCE_RECORD_REF,
            geometry_wkb_hex=shapely.wkb.dumps(shapely.geometry.box(*_AOI)).hex(),
            attributes_json={"country_code": "ES"},
        ),
        SimpleNamespace(
            source_record_ref=REGION_BUFFERED_SOURCE_RECORD_REF,
            geometry_wkb_hex=shapely.wkb.dumps(
                shapely.geometry.box(*buffered_bbox)
            ).hex(),
            attributes_json={"buffered_from": REGION_SOURCE_RECORD_REF},
        ),
    ]
    region_result = SimpleNamespace(batch=SimpleNamespace(features=features))

    params = {
        "feature_type_id": "x",
        "region_record_ref": REGION_BUFFERED_SOURCE_RECORD_REF,
        "fetch": {"provider": "worldpop", "year": 2024, "variant": "constrained"},
        "fetch_cache_dir": str(tmp_path),
    }
    RasterGridLoader.resolve_runtime_params(params, {"region": region_result})
    assert tuple(round(c, 2) for c in seen["bbox"]) == buffered_bbox  # type: ignore[union-attr]


@pytest.mark.unit
def test_resolve_runtime_params_prefers_explicit_worldpop_country(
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
        **_kw: object,
    ) -> Path:
        seen["alpha2"] = alpha2
        return clip

    monkeypatch.setattr(pf, "fetch_population_raster", fake_fetch)

    poly = shapely.geometry.box(*_AOI)
    feat = SimpleNamespace(
        source_record_ref=REGION_SOURCE_RECORD_REF,
        geometry_wkb_hex=shapely.wkb.dumps(poly).hex(),
        attributes_json={"country_code": "IT"},
    )
    region_result = SimpleNamespace(batch=SimpleNamespace(features=[feat]))
    params = {
        "feature_type_id": "x",
        "fetch": {"provider": "worldpop", "year": 2024, "variant": "constrained"},
        "fetch_cache_dir": str(tmp_path),
        "fetch_country_alpha2": "ES",
    }

    RasterGridLoader.resolve_runtime_params(params, {"region": region_result})
    assert seen["alpha2"] == "ES"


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


@pytest.mark.unit
def test_worldpop_bytes_land_in_the_bound_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The PR's core claim: with a catalog bound, BOTH population artifacts
    (country source + AOI clip) become leased catalog rows — inside the
    shared-cache budget, GC and verification — instead of bare files."""
    from ghsci.cache import artifact_cache_for

    def fake_download(url: str, dest: Path, **_kw: object) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_population_raster(dest, **_COUNTRY_KW)

    monkeypatch.setattr(pf, "download_to_file", fake_download)
    catalog = tmp_path / "global.sqlite"
    spec = PopulationFetchSpec(provider="worldpop", year=2024, variant="constrained")

    out = _fetch_worldpop(
        spec,
        ["ESP"],
        _AOI,
        tmp_path / "pop",
        cache_catalog_path=catalog,
        cache_enabled=True,
    )

    assert out.exists()
    records = artifact_cache_for(str(catalog.resolve()))._repo.list_artifacts()
    kinds = sorted(r.artifact_kind for r in records)
    assert kinds == ["population_clip", "population_source"]
    assert all(r.state == "ready" and r.size_bytes > 0 for r in records)
    # No stray bare files outside the catalog's generation dirs: everything
    # under the population root belongs to a recorded landing path.
    recorded = {Path(r.landing_path).resolve() for r in records}
    for f in (tmp_path / "pop").rglob("*.tif"):
        assert any(f.resolve().is_relative_to(root) for root in recorded), f


# ---- the fetch area follows the grid ---------------------------------------


def _resolve_fetch_bbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    region_bounds: tuple[float, float, float, float],
    grain: dict[str, object],
) -> tuple[float, float, float, float]:
    """The lon/lat box ``resolve_runtime_params`` asks the fetch for."""
    import shapely.geometry
    import shapely.wkb

    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    clip = tmp_path / "clip.tif"
    clip.write_bytes(b"fake-geotiff")
    seen: dict[str, tuple[float, float, float, float]] = {}

    def fake_fetch(spec: Any, bbox: Any, *_a: Any, **_kw: Any) -> Path:
        seen["bbox"] = bbox
        return clip

    monkeypatch.setattr(pf, "fetch_population_raster", fake_fetch)
    region = SimpleNamespace(
        batch=SimpleNamespace(
            features=[
                SimpleNamespace(
                    source_record_ref=REGION_SOURCE_RECORD_REF,
                    geometry_wkb_hex=shapely.wkb.dumps(
                        shapely.geometry.box(*region_bounds)
                    ).hex(),
                    attributes_json={"country_code": "ES"},
                )
            ]
        )
    )
    params = {
        "feature_type_id": "x",
        "fetch": {"provider": "ghsl", "year": 2024},
        "fetch_cache_dir": str(tmp_path),
        **grain,
    }
    RasterGridLoader.resolve_runtime_params(params, {"region": region})
    return seen["bbox"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("grain", "margin_m"),
    [
        ({}, 0.0),  # raster_pixels: the window is clipped to the region itself
        ({"grid_method": "metric_regular", "grid_size_m": 2000.0}, 3000.0),
    ],
)
def test_fetch_margin_for_a_fishnet_follows_its_size_not_the_buffer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    grain: dict[str, object],
    margin_m: float,
) -> None:
    """A fishnet is rotated against lon/lat, so its cells reach by the diagonal: 1.5
    sides past the region, in ground metres; ``raster_pixels`` reaches for nothing."""
    from pyproj import Geod

    west, south, east, north = _resolve_fetch_bbox(tmp_path, monkeypatch, _AOI, grain)

    geod = Geod(ellps="WGS84")
    mid_lat = (_AOI[1] + _AOI[3]) / 2
    reach = {
        "west": geod.inv(west, mid_lat, _AOI[0], mid_lat)[2],
        "east": geod.inv(_AOI[2], mid_lat, east, mid_lat)[2],
        "south": geod.inv(_AOI[0], south, _AOI[0], _AOI[1])[2],
        "north": geod.inv(_AOI[0], _AOI[3], _AOI[0], north)[2],
    }
    for side, metres in reach.items():
        # UTM's scale factor (0.9996-1.0004) is why this is not exact.
        assert metres == pytest.approx(margin_m, rel=0.003, abs=1.0), side


# Latitudes from the equator to Tromso and Punta Arenas: a Mollweide cell is not the
# size it says on the ground, and how much it differs depends on where it is.
_PLACES = [
    ("equator", 0.0, 0.0),
    ("las_palmas", -15.43, 28.10),
    ("san_francisco", -122.42, 37.77),
    ("helsinki", 24.94, 60.19),
    ("oslo", 10.75, 59.92),
    ("reykjavik", -21.90, 64.13),
    ("tromso", 18.95, 69.65),
    ("punta_arenas", -70.91, -53.16),
    ("sydney", 151.21, -33.87),
]


def _touching_cells(region_bounds: Any, grid: Any) -> list[Any]:
    """Every cell of ``grid`` (as a polygon in the lattice CRS) that touches the region,
    enumerated independently of the code under test."""
    import math

    import shapely
    import shapely.ops as sops
    from pyproj import Transformer
    from shapely.geometry import box

    to_grid = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True)
    polygon = sops.transform(
        to_grid.transform, shapely.segmentize(box(*region_bounds), 0.0005)
    )
    c = float(grid.cell_size_m)
    min_x, min_y, max_x, max_y = polygon.bounds
    return [
        cell
        for i in range(math.floor(min_x / c), math.ceil(max_x / c))
        for j in range(math.floor(min_y / c), math.ceil(max_y / c))
        if (cell := box(i * c, j * c, (i + 1) * c, (j + 1) * c)).intersects(polygon)
    ]


@pytest.mark.unit
@pytest.mark.parametrize("level", ["100m", "200m", "500m", "1000m"])
@pytest.mark.parametrize("place", _PLACES, ids=[p[0] for p in _PLACES])
@pytest.mark.parametrize("offset", [0.0, 0.0137])
def test_the_fetch_area_covers_every_cell_that_touches_the_region(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    place: tuple[str, float, float],
    level: str,
    offset: float,
) -> None:
    """The cells that touch a region reach past it. The margin used to be metres on the
    ground, which stops short where a Mollweide cell is taller than it says (about 17 %
    at 60 degrees north): the cells on the edge hung off the clip, for GHSL as for
    WorldPop (whose window then lost its padding to rounding). The fetch area is derived
    from the lattice itself, so every cell is covered, whatever the latitude, level and
    where the region falls against the lattice lines."""
    import shapely
    from pyproj import Transformer
    from rasterio.transform import Affine

    from ghsci.loaders.builtins._grid_registry import get_grid

    _, lon, lat = place
    region_bounds = (
        lon + offset,
        lat + offset,
        lon + offset + 0.03,
        lat + offset + 0.03,
    )
    name = f"g1_mollweide_{level}"
    grid = get_grid(name)
    bbox = _resolve_fetch_bbox(
        tmp_path,
        monkeypatch,
        region_bounds,
        {"grid_method": "canonical", "active_grid_name": name},
    )

    to_lonlat = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    pixel = 0.00083333333  # WorldPop's 3 arc-second
    stub = SimpleNamespace(
        transform=Affine(pixel, 0.0, -180.0, 0.0, -pixel, 90.0),
        width=round(360.0 / pixel),
        height=round(180.0 / pixel),
    )
    window = pf._padded_window(stub, bbox)
    assert window is not None
    win_west = -180.0 + window.col_off * pixel
    win_east = win_west + window.width * pixel
    win_north = 90.0 - window.row_off * pixel
    win_south = win_north - window.height * pixel
    ghsl_min_x, ghsl_min_y, ghsl_max_x, ghsl_max_y = pf.ghsl_bounds(bbox)

    cells = _touching_cells(region_bounds, grid)
    assert cells
    for cell in cells:
        ring = shapely.segmentize(cell, grid.cell_size_m / 4).exterior.coords
        x, y = zip(*ring, strict=True)
        lons, lats = to_lonlat.transform(x, y)
        extent = (min(lons), min(lats), max(lons), max(lats))
        # The box handed to the fetch holds the whole cell...
        assert bbox[0] <= extent[0] and bbox[1] <= extent[1], (cell.bounds, bbox)
        assert extent[2] <= bbox[2] and extent[3] <= bbox[3], (cell.bounds, bbox)
        # ...so does the WorldPop window cut for it...
        assert win_west <= extent[0] and extent[2] <= win_east, cell.bounds
        assert win_south <= extent[1] and extent[3] <= win_north, cell.bounds
        # ...and so does the GHSL clip (in the lattice's own CRS).
        c_min_x, c_min_y, c_max_x, c_max_y = cell.bounds
        assert ghsl_min_x <= c_min_x and c_max_x <= ghsl_max_x, cell.bounds
        assert ghsl_min_y <= c_min_y and c_max_y <= ghsl_max_y, cell.bounds


@pytest.mark.unit
@pytest.mark.parametrize("fraction", [0.0, 0.31, 0.77, 0.999])
def test_a_worldpop_window_rounds_outward_and_keeps_a_pixel_of_padding(
    fraction: float,
) -> None:
    """``int(offset) + int(width)`` padded by two pixels left NO padding on the east
    and south when both fractions were large (0.15 px at 10.9 + 20.95)."""
    from rasterio.transform import Affine

    pixel = 0.001
    stub = SimpleNamespace(
        transform=Affine(pixel, 0.0, 0.0, 0.0, -pixel, 1.0), width=1000, height=1000
    )
    west = (10 + fraction) * pixel
    east = west + (20 + fraction) * pixel
    south = 1.0 - (40 + fraction) * pixel
    north = 1.0 - (10 + fraction) * pixel

    window = pf._padded_window(stub, (west, south, east, north))

    assert window is not None
    assert window.col_off * pixel <= west - pixel * 0.999
    assert (window.col_off + window.width) * pixel >= east + pixel * 0.999
    assert 1.0 - window.row_off * pixel >= north + pixel * 0.999
    assert 1.0 - (window.row_off + window.height) * pixel <= south - pixel * 0.999


@pytest.mark.unit
def test_a_download_that_is_not_a_raster_is_never_catalogued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP 200 with a maintenance page: it must fail loudly, and the next call
    must download again instead of hitting a cached bad "raster"."""
    calls: list[str] = []

    def error_page(url: str, dest: Path, *, timeout_s: float) -> None:
        calls.append(url)
        dest.write_text("<html>Service temporarily unavailable</html>")

    monkeypatch.setattr(pf, "_download_member", error_page)
    spec = PopulationFetchSpec(provider="worldpop", year=2024)

    for _ in range(2):
        with pytest.raises(ValueError, match="did not download as a GeoTIFF"):
            _wp(spec, "ESP", _AOI, tmp_path)
    assert len(calls) == 2, "a bad file must not become a cache hit"


@pytest.mark.unit
def test_a_download_in_another_crs_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def projected(url: str, dest: Path, *, timeout_s: float) -> None:
        write_population_raster(
            dest, shape=(4, 4), origin=(0.0, 400.0), pixel=100.0, crs="ESRI:54009"
        )

    monkeypatch.setattr(pf, "_download_member", projected)
    spec = PopulationFetchSpec(provider="worldpop", year=2024)

    with pytest.raises(ValueError, match="not a non-empty WGS84"):
        _wp(spec, "ESP", _AOI, tmp_path)


# ---- what a request resolves to (provenance) ---------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("request_spec", "year", "release", "dataset_id", "projection"),
    [
        # 2022 is nearer 2020 than 2025; 2026 is past the last epoch but one.
        (
            {"provider": "ghsl", "year": 2022},
            2020,
            "R2023A",
            "ghsl_ghs_pop_r2023a",
            False,
        ),
        (
            {"provider": "ghsl", "year": 2024},
            2025,
            "R2023A",
            "ghsl_ghs_pop_r2023a",
            True,
        ),
        (
            {"provider": "ghsl", "year": 2040},
            2030,
            "R2023A",
            "ghsl_ghs_pop_r2023a",
            True,
        ),
        (
            {"provider": "worldpop", "year": 2026},
            2026,
            "R2025A (2015-2030)",
            "worldpop_r2025a",
            None,
        ),
        # Unconstrained stops at 2020 and is a different release, cited as itself.
        (
            {"provider": "worldpop", "year": 2026, "variant": "unconstrained"},
            2020,
            "2000-2020 UN-adjusted",
            "worldpop_unadj_2000_2020",
            None,
        ),
        (
            {"provider": "worldpop", "year": 1990},
            2015,
            "R2025A (2015-2030)",
            "worldpop_r2025a",
            None,
        ),
    ],
)
def test_a_fetch_request_resolves_to_the_vintage_it_will_return(
    request_spec: dict[str, Any],
    year: int,
    release: str,
    dataset_id: str,
    projection: bool | None,
) -> None:
    """``projection`` is GHSL's to say (2025 and 2030 are); WorldPop does not, so it is
    unknown (None), not "no"."""
    product = pf.resolve_fetch_product(PopulationFetchSpec(**request_spec))

    assert (product["year"], product["release"]) == (year, release)
    assert (product["dataset_id"], product["projection"]) == (dataset_id, projection)
    # The fetch downloads exactly the year it reports.
    if request_spec["provider"] == "worldpop":
        url = pf.worldpop_url(
            request_spec.get("variant", "constrained"), "ESP", int(product["year"])
        )
        assert str(year) in url


@pytest.mark.unit
def test_a_request_without_a_year_cannot_be_resolved() -> None:
    with pytest.raises(ValueError, match="year must be set"):
        pf.resolve_fetch_product(PopulationFetchSpec(provider="ghsl"))


def _fetch_params(tmp_path: Path, **extra: Any) -> dict[str, Any]:
    return {
        "feature_type_id": "x",
        "fetch": {"provider": "worldpop", "year": 2026, "variant": "unconstrained"},
        "fetch_cache_dir": str(tmp_path),
        "dataset_id": "worldpop_r2025a",  # what the preset carries
        **extra,
    }


def _region_result() -> Any:
    import shapely.geometry
    import shapely.wkb

    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    return SimpleNamespace(
        batch=SimpleNamespace(
            features=[
                SimpleNamespace(
                    source_record_ref=REGION_SOURCE_RECORD_REF,
                    geometry_wkb_hex=shapely.wkb.dumps(
                        shapely.geometry.box(*_AOI)
                    ).hex(),
                    attributes_json={"country_code": "ES"},
                )
            ]
        )
    )


@pytest.mark.unit
def test_a_fetch_records_the_product_it_resolved_to_and_is_certified_as_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WorldPop's "unconstrained" is the 2000-2020 UN-adjusted release. The preset
    says R2025A, so without this the run was certified and cited as the wrong
    release and recorded the requested 2026 as its vintage."""
    from ghsci.loaders.builtins.raster_grid import (
        RasterGridLoader,
        RasterGridLoaderParams,
    )

    clip = tmp_path / "clip.tif"
    clip.write_bytes(b"fake-geotiff")
    monkeypatch.setattr(pf, "fetch_population_raster", lambda *a, **k: clip)

    resolved = RasterGridLoader.resolve_runtime_params(
        _fetch_params(tmp_path), {"region": _region_result()}
    )

    assert resolved["source_path"] == str(clip)
    assert resolved["dataset_id"] == "worldpop_unadj_2000_2020"
    assert resolved["fetch_resolved"]["year"] == 2020
    source = RasterGridLoader._population_source(  # noqa: SLF001
        RasterGridLoaderParams.model_validate(resolved), None
    )
    # What was read, not what was asked for (the request is the project's own and is
    # not recorded: a reused run would keep a stale one).
    assert source["fetch"]["year"] == 2020
    assert "requested_year" not in source["fetch"]
    assert source["dataset_id"] == "worldpop_unadj_2000_2020"
    assert source["certified"] is True
    assert source["warnings"] == []


@pytest.mark.unit
def test_a_custom_dataset_id_is_never_overridden_by_the_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    clip = tmp_path / "clip.tif"
    clip.write_bytes(b"fake-geotiff")
    monkeypatch.setattr(pf, "fetch_population_raster", lambda *a, **k: clip)
    custom = "custom:" + "a" * 64

    resolved = RasterGridLoader.resolve_runtime_params(
        _fetch_params(tmp_path, dataset_id=custom), {"region": _region_result()}
    )

    assert resolved["dataset_id"] == custom


@pytest.mark.unit
def test_an_explicit_upload_overrides_a_presets_fetch_spec(tmp_path: Path) -> None:
    """Leaving the preset's `fetch` in params made the manifest claim the uploaded
    file had been downloaded (with a vintage it never had)."""
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    params = _fetch_params(tmp_path, source_path=str(tmp_path / "mine.tif"))

    resolved = RasterGridLoader.resolve_runtime_params(params, {})

    assert "fetch" not in resolved and "fetch_resolved" not in resolved
    assert resolved["source_path"] == str(tmp_path / "mine.tif")


# ---- a region that reaches a border: one raster per country, mosaicked --------

_NODATA = -99999.0


def _national(
    path: Path,
    *,
    lon_range: tuple[float, float],
    value: float,
    origin_lon: float = 0.0,
    nodata: float = _NODATA,
) -> None:
    """A national raster on the shared 0.01 deg lattice: ``value`` inside the
    country (``lon_range``), NoData outside its border, over lon 0-1, lat 0-1."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    lons = origin_lon + 0.01 * (np.arange(100) + 0.5)
    data = (
        np.where((lons >= lon_range[0]) & (lons < lon_range[1]), value, nodata)
        .astype("float32")[None, :]
        .repeat(100, axis=0)
    )
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=100,
        width=100,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(origin_lon, 1.0, 0.01, 0.01),
        nodata=nodata,
    ) as dst:
        dst.write(data, 1)


def _fake_national_downloads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Serve a tiny national raster per country: AAA holds lon < 0.5, BBB lon >= 0.5."""
    requested: list[str] = []
    countries = {"ESP": (0.0, 0.5, 10.0), "FRA": (0.5, 1.0, 20.0)}

    def fake(url: str, dest: Path, **_kw: object) -> None:
        iso3 = next(code for code in countries if f"/{code}/" in url)
        requested.append(iso3)
        low, high, value = countries[iso3]
        dest.parent.mkdir(parents=True, exist_ok=True)
        _national(dest, lon_range=(low, high), value=value)

    monkeypatch.setattr(pf, "download_to_file", fake)
    return requested


@pytest.mark.unit
def test_a_region_over_a_border_gets_both_countries_pixels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One country's raster is NoData across the border, which became zero people
    (Irun/Hendaye: 0 on the French side under WorldPop, 9,885 under GHSL). With the
    neighbour's raster mosaicked in, every pixel is a source pixel from the country
    that owns it."""
    import numpy as np
    import rasterio

    requested = _fake_national_downloads(monkeypatch)
    spec = PopulationFetchSpec(provider="worldpop", year=2024)
    bbox = (0.40, 0.40, 0.60, 0.60)  # straddles the border at lon 0.5

    alone = fetch_population_raster(spec, bbox, "ES", tmp_path / "alone")
    both = fetch_population_raster(
        spec, bbox, "ES", tmp_path / "both", also_countries=["FRA"]
    )

    with rasterio.open(alone) as one, rasterio.open(both) as two:
        spanish = one.read(1)
        mosaic = two.read(1)
        assert (spanish == _NODATA).any(), "the foreign side is NoData on its own"
        # The mosaic fills the foreign side from the neighbour, and leaves the home
        # side exactly as it was: nothing was resampled.
        home = spanish != _NODATA
        assert set(np.unique(mosaic[home])) == {10.0}
        assert 20.0 in set(np.unique(mosaic))
        assert (mosaic != _NODATA).all(), "every pixel in the clip has an owner"
        assert two.crs == one.crs and two.res == one.res
    assert requested == ["ESP", "ESP", "FRA"]  # alone: ESP; both: ESP (new cache) + FRA


@pytest.mark.unit
def test_the_countries_a_clip_mosaics_are_part_of_its_cache_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_national_downloads(monkeypatch)
    spec = PopulationFetchSpec(provider="worldpop", year=2024)
    bbox = (0.40, 0.40, 0.60, 0.60)

    one = fetch_population_raster(spec, bbox, "ES", tmp_path)
    two = fetch_population_raster(spec, bbox, "ES", tmp_path, also_countries=["FRA"])
    again = fetch_population_raster(spec, bbox, "ES", tmp_path, also_countries=["FRA"])

    assert one != two and two == again
    assert "ESP-FRA" in two.name


@pytest.mark.unit
def test_a_country_that_does_not_reach_the_aoi_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A neighbour detected from a generalised outline may have no pixels in the clip;
    it must not fail the fetch or add anything."""
    import rasterio

    _fake_national_downloads(monkeypatch)
    spec = PopulationFetchSpec(provider="worldpop", year=2024)
    # West of the border by a wide margin: FRA's raster is NoData here (but overlaps).
    far = fetch_population_raster(
        spec, (0.10, 0.10, 0.20, 0.20), "ES", tmp_path, also_countries=["FRA"]
    )
    with rasterio.open(far) as src:
        assert set(src.read(1).flatten()) == {10.0}


@pytest.mark.unit
def test_a_raster_off_the_shared_grid_is_refused_not_resampled(
    tmp_path: Path,
) -> None:
    import rasterio

    home = tmp_path / "home.tif"
    off = tmp_path / "off.tif"
    _national(home, lon_range=(0.0, 0.5), value=10.0)
    _national(
        off, lon_range=(0.5, 1.0), value=20.0, origin_lon=0.005
    )  # half a pixel off
    with rasterio.open(home) as src:
        assert src.res == (0.01, 0.01)

    with pytest.raises(ValueError, match="not on one pixel grid"):
        pf._window_clip_to_4326([home, off], (0.4, 0.4, 0.6, 0.6), tmp_path / "out.tif")


@pytest.mark.unit
def test_a_mosaic_reads_each_file_by_its_own_nodata(tmp_path: Path) -> None:
    """The national files need not agree on their NoData value. Judging the second
    file by the first one's copied its own marker into the clip as if it were a count
    wherever neither country had data, and the loader then blamed "negative values" on
    a file nobody had made."""
    import numpy as np
    import rasterio

    other_nodata = -3.4028234663852886e38  # float32 min
    home = tmp_path / "home.tif"
    away = tmp_path / "away.tif"
    _national(home, lon_range=(0.0, 0.5), value=10.0)  # NoData -99999
    _national(away, lon_range=(0.7, 1.0), value=20.0, nodata=other_nodata)

    out = tmp_path / "out.tif"
    pf._window_clip_to_4326([home, away], (0.4, 0.4, 0.9, 0.6), out)

    with rasterio.open(out) as src:
        clip = src.read(1)
        assert src.nodata == _NODATA
    assert set(np.unique(clip)) == {10.0, 20.0, _NODATA}, "no stray foreign marker"


@pytest.mark.unit
def test_a_ghsl_tile_off_the_lattice_is_refused_not_shifted(tmp_path: Path) -> None:
    """``merge`` rounds a tile's offset to whole pixels: a tile 50 m off the product's
    lattice would be moved by half a pixel without a word."""
    x0 = pf._GHSL_GRID_X0 + 16 * pf._GHSL_TILE_M  # west edge of column 17
    y0 = pf._GHSL_GRID_Y0 - 5 * pf._GHSL_TILE_M  # north edge of row 6
    good = write_population_raster(
        tmp_path / "good.tif",
        shape=(4, 4),
        origin=(x0 + 300.0, y0 - 200.0),
        pixel=100.0,
        crs="ESRI:54009",
    )
    pf._require_tiles_on_the_lattice([good])  # on the lattice: no error

    shifted = write_population_raster(
        tmp_path / "shifted.tif",
        shape=(4, 4),
        origin=(x0 + 350.0, y0 - 200.0),
        pixel=100.0,
        crs="ESRI:54009",
    )
    with pytest.raises(ValueError, match="not on the product's 100 m lattice"):
        pf._require_tiles_on_the_lattice([good, shifted])

    coarse = write_population_raster(
        tmp_path / "coarse.tif",
        shape=(4, 4),
        origin=(x0, y0),
        pixel=99.0,
        crs="ESRI:54009",
    )
    with pytest.raises(ValueError, match="not on the product's 100 m lattice"):
        pf._require_tiles_on_the_lattice([coarse])


@pytest.mark.unit
def test_the_ghsl_clip_cache_is_keyed_by_the_tiles_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A corrected tile index must not be answered with a clip built from the old one
    for the same bbox."""
    monkeypatch.setattr(pf, "_download_extract_ghsl_tile", _fake_ghsl_tile())
    spec = PopulationFetchSpec(provider="ghsl", year=2024)

    monkeypatch.setattr(pf, "ghsl_tiles_for_bbox", lambda _bbox: [(6, 17)])
    first = fetch_population_raster(spec, _AOI, None, tmp_path)
    monkeypatch.setattr(pf, "ghsl_tiles_for_bbox", lambda _bbox: [(6, 17), (6, 17)])
    second = fetch_population_raster(spec, _AOI, None, tmp_path)

    assert first != second


@pytest.mark.unit
def test_worldpop_countries_puts_the_project_country_first_and_requires_one() -> None:
    assert pf.worldpop_countries("ES", ["FRA", "ESP", "AND"]) == ["ESP", "FRA", "AND"]
    assert pf.worldpop_countries(None, ["FRA"]) == ["FRA"]
    with pytest.raises(ValueError, match="requires the project country"):
        pf.worldpop_countries(None, [])


@pytest.mark.unit
@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ((-1.82, 43.32, -1.74, 43.38), ["ESP", "FRA"]),  # Irun / Hendaye
        ((6.05, 46.15, 6.25, 46.27), ["CHE", "FRA"]),  # Geneva
        ((-9.25, 38.69, -9.09, 38.80), ["PRT"]),  # Lisbon: no border within reach
        ((-30.0, 28.0, -29.9, 28.1), []),  # open Atlantic
        # WorldPop has a raster of its own for each overseas unit, and none of them is in
        # France's or Norway's (France's alone is 186 MB of metropolitan France): the
        # outlines are map units, so a region next to French Guiana reaches GUF, not FRA.
        ((-54.08, 5.47, -54.00, 5.53), ["GUF", "SUR"]),  # Saint-Laurent / Albina
        ((-51.87, 3.82, -51.80, 3.88), ["BRA", "GUF"]),  # Saint-Georges / Oiapoque
        ((55.40, -20.92, 55.50, -20.85), ["REU"]),  # Saint-Denis, Reunion
        ((15.55, 78.20, 15.75, 78.25), ["SJM"]),  # Longyearbyen
        ((-68.30, 12.10, -68.20, 12.20), ["BES"]),  # Bonaire
        # Somaliland is inside Somalia's raster; Natural Earth codes it SOL.
        ((43.27, 9.58, 43.33, 9.63), ["ETH", "SOM"]),  # Tog Wajaale
        ((43.22, 11.43, 43.28, 11.49), ["DJI", "SOM"]),  # Loyada
        ((2.30, 48.84, 2.40, 48.88), ["FRA"]),  # metropolitan France is unchanged
    ],
)
def test_the_bundled_outlines_name_the_countries_a_region_reaches(
    region: tuple[float, float, float, float], expected: list[str]
) -> None:
    from shapely.geometry import box

    from ghsci.loaders.builtins._population_countries import countries_reaching

    reached = countries_reaching(box(*region), reach_m=1000.0)

    assert sorted(reached) == sorted(expected)


@pytest.mark.unit
def test_every_bundled_country_is_one_worldpop_publishes() -> None:
    """The file is built from WorldPop's directory listing, so a code in it can always
    be requested; Kosovo and Cyprus are the two Natural Earth spells differently."""
    from ghsci.loaders.builtins._population_countries import _outlines

    codes, _outlines_, _tree = _outlines()
    assert len(codes) == len(set(codes)) > 200
    assert {"ESP", "FRA", "XKX", "CYP", "VAT", "LIE"} <= set(codes)
    assert {"KOS", "CYN", "-99"}.isdisjoint(codes)


@pytest.mark.unit
def test_the_loader_asks_for_the_neighbours_of_a_worldpop_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The region polygon (not just its bbox) decides which countries are fetched, and
    the countries used are part of the product the run records."""
    import shapely.geometry
    import shapely.wkb

    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    border = (-1.82, 43.32, -1.74, 43.38)  # Irun / Hendaye
    clip = tmp_path / "clip.tif"
    clip.write_bytes(b"fake-geotiff")
    seen: dict[str, Any] = {}

    def fake_fetch(
        spec: Any, bbox: Any, alpha2: Any, cache_dir: Any, **kw: Any
    ) -> Path:
        seen.update(alpha2=alpha2, also=kw.get("also_countries"))
        return clip

    monkeypatch.setattr(pf, "fetch_population_raster", fake_fetch)
    region = SimpleNamespace(
        batch=SimpleNamespace(
            features=[
                SimpleNamespace(
                    source_record_ref=REGION_SOURCE_RECORD_REF,
                    geometry_wkb_hex=shapely.wkb.dumps(
                        shapely.geometry.box(*border)
                    ).hex(),
                    attributes_json={"country_code": "ES"},
                )
            ]
        )
    )
    params = {
        "feature_type_id": "x",
        "fetch": {"provider": "worldpop", "year": 2024},
        "fetch_cache_dir": str(tmp_path),
        "dataset_id": "worldpop_r2025a",
    }

    resolved = RasterGridLoader.resolve_runtime_params(params, {"region": region})

    assert seen["alpha2"] == "ES"
    assert sorted(seen["also"]) == ["ESP", "FRA"]  # the fetch puts the project's first
    assert resolved["fetch_resolved"]["countries"] == ["ESP", "FRA"]


@pytest.mark.unit
def test_ghsl_needs_no_country(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GHSL is seamless across borders; nothing about countries is looked up for it."""
    import shapely.geometry
    import shapely.wkb

    from ghsci.loaders.builtins import _population_countries
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    clip = tmp_path / "clip.tif"
    clip.write_bytes(b"fake-geotiff")
    monkeypatch.setattr(pf, "fetch_population_raster", lambda *a, **k: clip)

    def never(*_a: object, **_kw: object) -> list[str]:
        raise AssertionError("GHSL must not look up countries")

    monkeypatch.setattr(_population_countries, "countries_reaching", never)
    region = SimpleNamespace(
        batch=SimpleNamespace(
            features=[
                SimpleNamespace(
                    source_record_ref=REGION_SOURCE_RECORD_REF,
                    geometry_wkb_hex=shapely.wkb.dumps(
                        shapely.geometry.box(*_AOI)
                    ).hex(),
                    attributes_json={},
                )
            ]
        )
    )
    params = {
        "feature_type_id": "x",
        "fetch": {"provider": "ghsl", "year": 2024},
        "fetch_cache_dir": str(tmp_path),
    }

    resolved = RasterGridLoader.resolve_runtime_params(params, {"region": region})

    assert "countries" not in resolved["fetch_resolved"]


@pytest.mark.unit
def test_kosovo_has_a_worldpop_code_although_iso_does_not() -> None:
    assert alpha2_to_alpha3("XK") == "XKX"
    assert alpha2_to_alpha3("xk") == "XKX"


def _fake_downloads_with_a_gap(
    monkeypatch: pytest.MonkeyPatch, *, missing: str
) -> list[str]:
    """Like ``_fake_national_downloads``, but the server has no file for ``missing``:
    WorldPop publishes no 100 m raster for some codes (the Vatican, inside every Rome
    region; no UN-adjusted 2000-2020 one for Kosovo or Jersey)."""
    from ghsci.loaders._download import DownloadHTTPError

    requested = _fake_national_downloads(monkeypatch)
    serve = pf.download_to_file

    def fake(url: str, dest: Path, **kw: object) -> None:
        if f"/{missing}/" in url:
            raise DownloadHTTPError(
                f"population fetch failed: HTTP 404 for {url}", status_code=404
            )
        serve(url, dest, **kw)

    monkeypatch.setattr(pf, "download_to_file", fake)
    return requested


@pytest.mark.unit
def test_a_neighbour_without_a_published_raster_is_left_out_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rome reaches the Vatican, which has no 100 m WorldPop file: the fetch failed
    with HTTP 404 for every Rome region. The neighbour is now left out (its ground
    reads as NoData, i.e. unpopulated) and the report says so."""
    _fake_downloads_with_a_gap(monkeypatch, missing="FRA")
    spec = PopulationFetchSpec(provider="worldpop", year=2024)
    report: dict[str, Any] = {}

    clip = fetch_population_raster(
        spec,
        (0.40, 0.40, 0.60, 0.60),
        "ES",
        tmp_path,
        also_countries=["FRA"],
        report=report,
    )

    assert clip.exists()
    assert report == {"countries": ["ESP"], "countries_without_product": ["FRA"]}


@pytest.mark.unit
def test_the_projects_own_country_without_a_published_raster_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_downloads_with_a_gap(monkeypatch, missing="ESP")
    spec = PopulationFetchSpec(provider="worldpop", year=2024)

    with pytest.raises(
        ValueError, match="publishes no constrained 2024 raster for ESP"
    ):
        fetch_population_raster(spec, (0.40, 0.40, 0.60, 0.60), "ES", tmp_path)


@pytest.mark.unit
def test_a_server_error_on_a_neighbour_is_never_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only "this file does not exist" may drop a neighbour; an outage must surface,
    or a transient 503 would silently remove a country's people from the region."""
    from ghsci.loaders._download import DownloadHTTPError

    _fake_national_downloads(monkeypatch)
    serve = pf.download_to_file

    def flaky(url: str, dest: Path, **kw: object) -> None:
        if "/FRA/" in url:
            raise DownloadHTTPError(f"HTTP 503 for {url}", status_code=503)
        serve(url, dest, **kw)

    monkeypatch.setattr(pf, "download_to_file", flaky)
    spec = PopulationFetchSpec(provider="worldpop", year=2024)
    with pytest.raises(DownloadHTTPError):
        fetch_population_raster(
            spec, (0.40, 0.40, 0.60, 0.60), "ES", tmp_path, also_countries=["FRA"]
        )


@pytest.mark.unit
def test_a_clip_reaches_past_the_edge_of_a_national_raster_as_nodata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """National files are cropped tight to their country, so a coastal region reaches
    past the file's edge. The clip used to stop at the edge, the cells there hung off
    it, and the run failed. Past the edge is now NoData, and every pixel inside the
    file is copied exactly."""
    import numpy as np
    import rasterio

    _fake_national_downloads(monkeypatch)
    spec = PopulationFetchSpec(provider="worldpop", year=2024)
    bbox = (-0.05, 0.40, 0.20, 0.60)  # the ESP file starts at lon 0.0

    clip = fetch_population_raster(spec, bbox, "ES", tmp_path)

    with rasterio.open(clip) as src:
        data = src.read(1)
        assert src.bounds.left < -0.05  # reaches past the file's west edge
        west_of_file = int(round((0.0 - src.bounds.left) / src.res[0]))
        assert (data[:, :west_of_file] == _NODATA).all()
        assert set(np.unique(data[:, west_of_file:])) == {10.0}


@pytest.mark.unit
def test_provenance_names_a_neighbour_that_had_no_raster() -> None:
    """The run records what was read: the countries whose rasters were mosaicked, and
    a warning naming any neighbour whose part of the region reads as unpopulated
    because WorldPop publishes nothing for it."""
    from uuid import uuid4

    from ghsci.loaders.builtins.raster_grid import (
        RasterGridLoader,
        RasterGridLoaderParams,
    )

    params = RasterGridLoaderParams.model_validate(
        {
            "source_path": "unused.tif",
            "feature_type_id": str(uuid4()),
            "dataset_id": "worldpop_r2025a",
            "fetch_resolved": {
                "provider": "worldpop",
                "variant": "constrained",
                "year": 2026,
                "release": "R2025A (2015-2030)",
                "dataset_id": "worldpop_r2025a",
                "projection": None,
                "countries": ["ITA"],
                "countries_without_product": ["VAT"],
            },
        }
    )

    block = RasterGridLoader._population_source(params, None)

    assert block["fetch"]["countries"] == ["ITA"]
    assert block["warnings"] == [
        "WorldPop publishes no raster for VAT: its part of the region reads as "
        "unpopulated"
    ]


@pytest.mark.unit
def test_a_fetch_certifies_only_the_dataset_it_fetched() -> None:
    """A fetch proves the raster is the product it fetched, nothing else: the upload
    preset (GHS-POP) given a WorldPop fetch is WorldPop data, and must not be cited
    as GHS-POP on the grids that read any raster."""
    from uuid import uuid4

    from ghsci.loaders.builtins.raster_grid import (
        RasterGridLoader,
        RasterGridLoaderParams,
    )

    def params(dataset_id: str) -> Any:
        return RasterGridLoaderParams.model_validate(
            {
                "source_path": "unused.tif",
                "feature_type_id": str(uuid4()),
                "dataset_id": dataset_id,
                "fetch_resolved": {
                    "provider": "worldpop",
                    "variant": "constrained",
                    "year": 2026,
                    "release": "R2025A (2015-2030)",
                    "dataset_id": "worldpop_r2025a",
                    "projection": None,
                },
            }
        )

    assert RasterGridLoader._certified(params("worldpop_r2025a"), None)
    assert not RasterGridLoader._certified(params("ghs_pop_2023a"), None)


@pytest.mark.unit
def test_every_builtin_dataset_is_cited_with_its_doi_and_its_preset_agrees() -> None:
    """Each run records the citation of the dataset it was certified as. The WorldPop
    preset used to cite a DOI that does not exist (10.5258/SOTON/WP00803); the
    certifications now carry DataCite's records, and the presets quote the same."""
    from ghsci.catalog.presets import preset_registry
    from ghsci.loaders.builtins._population_dataset_registry import (
        get_population_dataset,
    )

    for dataset_id in (
        "ghs_pop_2023a",
        "ghsl_ghs_pop_r2023a",
        "worldpop_r2025a",
        "worldpop_unadj_2000_2020",
    ):
        citation = get_population_dataset(dataset_id).citation
        assert citation is not None and "doi:10." in citation, dataset_id
    for preset_id in ("ghs_pop_2023a", "ghsl_ghs_pop_r2023a", "worldpop_r2025a"):
        assert preset_registry.get(preset_id).metadata.citations == [
            get_population_dataset(preset_id).citation
        ], preset_id


@pytest.mark.unit
def test_a_clip_names_the_product_it_was_cut_from(tmp_path: Path) -> None:
    """Earth Engine reads a product on its own pyramid: the clip carries the product's
    size and corner, so a reader of the cut can read it the same way."""
    import rasterio

    from ghsci.imagery.ee_emulation import product_tags

    home = tmp_path / "home.tif"
    _national(home, lon_range=(0.0, 1.0), value=10.0)
    pf._window_clip_to_4326([home], (0.4, 0.4, 0.6, 0.6), tmp_path / "wp.tif")
    with rasterio.open(tmp_path / "wp.tif") as src:
        assert src.tags().items() >= product_tags(100, (0.0, 1.0)).items()

    x0 = pf._GHSL_GRID_X0 + 16 * pf._GHSL_TILE_M
    y0 = pf._GHSL_GRID_Y0 - 5 * pf._GHSL_TILE_M
    tile = write_population_raster(
        tmp_path / "tile.tif",
        shape=(4, 4),
        origin=(x0, y0),
        pixel=100.0,
        crs="ESRI:54009",
    )
    pf._mosaic_clip([tile], (x0, y0 - 200.0, x0 + 200.0, y0), tmp_path / "g.tif")
    with rasterio.open(tmp_path / "g.tif") as src:
        assert (
            src.tags().items()
            >= product_tags(360_820, (pf._GHSL_GRID_X0, pf._GHSL_GRID_Y0)).items()
        )
