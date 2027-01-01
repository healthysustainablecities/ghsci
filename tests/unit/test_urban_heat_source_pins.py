"""Urban heat's own inputs under ``legacy_open`` are pinned, one part per file: the GRDI
copy, the climate zone map, WorldPop's age structure and the water polygons. The season
and its scenes are ``heat_season``'s and the hot-season layers' pins, and reach heat as
their upstream identity."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ghsci._hashing import tagged_digest
from ghsci.loaders.builtins import (
    _age_structure,
    _legacy_heat_files,
    _urban_heat_legacy,
)
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
from ghsci.loaders.pins import SourcePinUnavailable
from ghsci.loaders.types import ResolvedSource
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """WorldPop's downloads faked, and the water polygons (864 MB) a fixed pin."""

    def water(p: Any, pin: ResolvedSource | None, **_: Any) -> ResolvedSource:
        return pin or ResolvedSource(
            source_key=_urban_heat_legacy.selectors(p)["water"],
            provider="osmdata",
            source_uri="water",
            identity_sha256="water",
            resolved_at=datetime.now(UTC),
            metadata={},
        )

    monkeypatch.setattr(_urban_heat_legacy, "water_source", water)
    return s2.heat_setup(tmp_path, monkeypatch)


def _params(tmp_path: Path, setup: dict[str, Any]) -> dict[str, Any]:
    """What ``resolve_runtime_params`` gives the selectors: the method, the season's
    year and legacy's scale, and the countries the region reaches."""
    return {
        "method": "legacy_open",
        "year": 2025,
        "legacy_scale_m": 100.0,
        "age_countries": ["ITA"],
        "fetch_cache_dir": str(tmp_path / "cache"),
    }


def _resolve(
    params: dict[str, Any],
    pinned: dict[str, ResolvedSource] | None = None,
    mode: str = "use_available",
) -> dict[str, ResolvedSource]:
    return UrbanHeatLoader.resolve_source_with_context(
        params,
        cache_catalog_path=None,
        cache_enabled=True,
        source_update_mode=mode,  # type: ignore[arg-type]
        pinned=pinned or {},
    )


def test_urban_heat_inputs_are_pinned_per_file(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(tmp_path, setup)
    selectors = UrbanHeatLoader.source_selector(params)
    assert set(selectors) == {"grdi", "lcz", "age_structure/ITA", "water"}
    first = _resolve(params)
    assert {part: s.source_key for part, s in first.items()} == selectors
    # no GRDI copy on this deployment: that absence is what is pinned
    assert first["grdi"].identity_sha256 == tagged_digest("grdi_absent", 2025)
    assert first["grdi"].metadata["missing_files"]
    # a country is its own part: its files are one cached artifact, kept by one
    # of their SHA-256s, and WorldPop replaces them in place
    age = first["age_structure/ITA"]
    assert age.content_sha256 is not None
    assert age.metadata["replaced_in_place"] is True

    # a rerun reads what is pinned, and downloads nothing again
    asked = len(setup["urls"])
    assert _resolve(params, first) == first
    assert len(setup["urls"]) == asked

    # another year asks for other files: a new selector, so the pin does not apply
    other = UrbanHeatLoader.source_selector(params | {"year": 2024})
    assert other["age_structure/ITA"] != selectors["age_structure/ITA"]

    # WorldPop serves other bytes once the kept copy is gone: refused by name
    shutil.rmtree(tmp_path / "cache" / "worldpop_age_structure")
    download = _age_structure._download_worldpop_member

    def republished(url: str, dest: Path, *, timeout_s: float) -> None:
        download(url, dest, timeout_s=timeout_s)
        with dest.open("ab") as file:
            file.write(b"\0")

    monkeypatch.setattr(_age_structure, "_download_worldpop_member", republished)
    with pytest.raises(SourcePinUnavailable) as raised:
        _resolve(params, first)
    assert raised.value.dataset == "WorldPop age structure"
    # the update check moves to them
    moved = _resolve(params, mode="check_for_updates")
    assert moved["age_structure/ITA"].identity_sha256 != (
        first["age_structure/ITA"].identity_sha256
    )


def test_grdi_added_later_waits_for_an_update_check(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(tmp_path, setup)
    absent = _resolve(params)
    s2.grdi_copy(tmp_path, monkeypatch)
    # pinned: the project keeps reading without GRDI
    assert _resolve(params, absent)["grdi"] == absent["grdi"]
    # unpinned (an update check): the copy is seen, by its files' SHA-256
    present = _resolve(params, mode="check_for_updates")["grdi"]
    assert present.identity_sha256 != absent["grdi"].identity_sha256
    assert present.metadata["missing_files"] == []

    # a pinned copy that leaves the deployment fails by name
    shutil.rmtree(tmp_path / "reference" / "grdi")
    with pytest.raises(SourcePinUnavailable) as raised:
        _resolve(params, {**absent, "grdi": present})
    assert raised.value.dataset == "Global Gridded Relative Deprivation Index (GRDI)"


def test_the_layers_written_follow_the_pinned_grdi(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy put there later is read by nothing until the pin moves."""
    from ghsci.imagery import heat_inputs
    from ghsci.loaders.builtins import _legacy_heat_files
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoaderParams

    params = _params(tmp_path, setup)
    absent = _resolve(params)
    s2.grdi_copy(tmp_path, monkeypatch)
    read: dict[str, Any] = {}
    monkeypatch.setattr(_age_structure, "read", lambda *a, **k: (None, {}))
    monkeypatch.setattr(
        _legacy_heat_files, "water_identity", lambda ctx: (None, "water")
    )
    monkeypatch.setattr(heat_inputs, "open_inputs", lambda *a, **k: read.update(k))
    region = s2.utm_box(0, 400).wkt
    p = UrbanHeatLoaderParams.model_validate(
        params | {"region_wkt": region, "buffered_wkt": region}
    )
    details: dict[str, Any] = {}
    _urban_heat_legacy._open(None, p, absent, {}, None, details)  # type: ignore[arg-type]
    assert read["grdi"] is None
    assert details["grdi"]["missing_files"]


def test_the_cache_budget_keeps_the_pinned_worldpop_files(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """WorldPop replaces a file at the same address: once evicted, the pinned
    bytes could not be fetched again, so a pin keeps them out of the budget."""
    from ghsci.cache.maintenance import enforce_shared_cache_budget
    from ghsci.cache.sources import SourceCatalog
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from tests.unit.test_cache_artifact_service import _project

    catalog_path = tmp_path / "global.sqlite"
    plane = SqliteControlPlane(catalog_path)
    try:
        project = _project(plane)
        params = _params(tmp_path, setup)
        resolved = UrbanHeatLoader.resolve_source_with_context(
            params,
            cache_catalog_path=catalog_path,
            cache_enabled=True,
            source_update_mode="use_available",
            pinned={},
        )
        sources = SourceCatalog(catalog_path)
        try:
            for part, source in resolved.items():
                sources.pin_project_source(
                    project_id=project,
                    loader_role="urban_heat",
                    source_part=part,
                    provider=source.provider,
                    source_key=source.source_key,
                    identity_sha256=source.identity_sha256,
                    content_sha256=source.content_sha256,
                    resolved_json=source.model_dump_json(),
                )
        finally:
            sources.close()
        kept = tmp_path / "cache" / "worldpop_age_structure"
        retained = plane.cache_catalog.list_retained_artifacts()
        assert {a.artifact_kind for a in retained} == {"worldpop_age_structure"}
        # a budget of nothing: only what the pins hold stays
        enforce_shared_cache_budget(
            tmp_path / "cache", plane.cache_catalog, max_bytes=0
        )
    finally:
        plane.close()
    assert any(path.suffix == ".tif" for path in kept.rglob("*"))


def test_another_projects_update_check_keeps_the_pinned_worldpop_files(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """WorldPop republishes; project B's update check downloads the new files
    into the shared slot. Project A's pin still finds the files it was prepared
    from, at resolve and when its run reads them."""
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoaderParams

    catalog_path = tmp_path / "global.sqlite"
    params = _params(tmp_path, setup)

    def resolve(
        pinned: dict[str, ResolvedSource], mode: str
    ) -> dict[str, ResolvedSource]:
        return UrbanHeatLoader.resolve_source_with_context(
            params,
            cache_catalog_path=catalog_path,
            cache_enabled=True,
            source_update_mode=mode,  # type: ignore[arg-type]
            pinned=pinned,
        )

    first = resolve({}, "use_available")
    download = _age_structure._download_worldpop_member

    def republished(url: str, dest: Path, *, timeout_s: float) -> None:
        download(url, dest, timeout_s=timeout_s)
        with dest.open("ab") as file:
            file.write(b"\0")

    monkeypatch.setattr(_age_structure, "_download_worldpop_member", republished)
    moved = resolve({}, "check_for_updates")
    part = "age_structure/ITA"
    assert moved[part].identity_sha256 != first[part].identity_sha256
    assert resolve(first, "use_available") == first
    # the run reads the pinned files too
    resolved = UrbanHeatLoaderParams.model_validate(params)
    files = _age_structure.country_files(
        resolved.age_countries,
        resolved.year,
        tmp_path / "cache" / _age_structure.NAMESPACE,
        cache_catalog_path=catalog_path,
        cache_enabled=True,
        force=False,
        pinned=first,
    )
    assert _age_structure.identity(files["ITA"])[0] == first[part].identity_sha256


def test_heat_pins_are_named_as_the_data_page_names_them() -> None:
    from ghsci.catalog.imagery_datasets import HEAT_DATASETS
    from ghsci.loaders.pins import URBAN_HEAT_DATASETS

    parts = ("grdi", "lcz", "age_structure")
    assert {k: URBAN_HEAT_DATASETS[k] for k in parts} == {
        "grdi": HEAT_DATASETS["grdi"].title,
        "lcz": HEAT_DATASETS["lcz"].title,
        "age_structure": HEAT_DATASETS["worldpop_age"].title,
    }


def test_the_water_polygons_pin_names_the_kept_files_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its identity mixes in the day of the download; the store's size budget keeps
    a file by the hash of its bytes, so the pin carries that too."""
    from ghsci._hashing import sha256_file
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoaderParams

    kept = tmp_path / "water.zip"
    kept.write_bytes(b"polygons")
    monkeypatch.setattr(
        _legacy_heat_files,
        "water_polygons_at",
        lambda *_a, **_k: (
            f"/vsizip/{kept}/{_legacy_heat_files._SHAPEFILE}",
            "2026-12-22",
        ),
    )
    p = UrbanHeatLoaderParams.model_validate(
        _params(tmp_path, {}) | {"fetch_cache_dir": str(tmp_path)}
    )
    pin = _urban_heat_legacy.water_source(
        p, None, cache_catalog_path=None, cache_enabled=True, force=False
    )
    assert pin.content_sha256 == sha256_file(kept) != pin.identity_sha256


def test_an_earlier_water_pin_gains_the_hash_of_the_file_it_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pin made before pins carried it. Nothing is downloaded for it, and a store
    that has since moved to another file leaves it as it was."""
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoaderParams

    downloads: list[Path] = []

    def download(_url: str, dest: Path, **_kwargs: Any) -> None:
        downloads.append(dest)
        from tests._support.legacy_heat_offline import water_archive

        water_archive(dest, b"polygons %d" % len(downloads))

    monkeypatch.setattr(_legacy_heat_files, "download_to_file", download)
    p = UrbanHeatLoaderParams.model_validate(
        _params(tmp_path, {}) | {"fetch_cache_dir": str(tmp_path)}
    )

    def source(pin: ResolvedSource | None, *, force: bool = False) -> ResolvedSource:
        return _urban_heat_legacy.water_source(
            p,
            pin,
            cache_catalog_path=tmp_path / "global.sqlite",
            cache_enabled=True,
            force=force,
        )

    whole = source(None)
    earlier = whole.model_copy(update={"content_sha256": None})
    assert source(earlier) == whole
    source(None, force=True)
    assert source(earlier) == earlier
    shutil.rmtree(tmp_path / _legacy_heat_files.KIND)
    assert source(earlier) == earlier
    assert len(downloads) == 2


def test_without_the_download_store_the_error_says_how_to_fix(tmp_path: Path) -> None:
    """``legacy_open`` keeps the water polygons in the download store: with the cache
    off the run stops and names the setting that turns it on."""
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoaderParams

    p = UrbanHeatLoaderParams.model_validate(_params(tmp_path, {}))
    with pytest.raises(ValueError, match="GHSCI_CACHE__ENABLED"):
        _urban_heat_legacy.water_source(
            p, None, cache_catalog_path=None, cache_enabled=False, force=False
        )
