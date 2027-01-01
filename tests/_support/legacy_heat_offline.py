"""Heat's open route (``legacy_open``) offline: MODIS, both scene catalogues and their
readers, and heat's own inputs answer constants, so a real run of the four heat loaders
reads nothing remote. The scene lists are the returned dict's, which a test may change
between runs; set one to raise to stand for an outage."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from ghsci.imagery import heat_inputs, landsat, legacy_heat, modis, sentinel2
from ghsci.loaders.builtins import _legacy_heat_files, _urban_heat_legacy
from ghsci.loaders.types import ResolvedSource
from ghsci.settings.deployment import UsgsSettings

#: Hottest from July: the season is July to October.
MONTHLY = [0.0, 1, 2, 3, 4, 5, 30, 31, 32, 33, 6, 7]


def _constant(points: dict[str, Any], value: float) -> dict[str, Any]:
    return {
        n: (np.full(p.x.shape, value), np.ones(p.x.shape)) for n, p in points.items()
    }


def offline(monkeypatch: Any) -> dict[str, Any]:
    """Stub every read of heat's open route; returns what each catalogue answers
    (``landsat``, ``sentinel2``: scene ids; ``modis``: ``None``, or an exception the
    MODIS search raises) and the calls made (``reads``)."""
    state: dict[str, Any] = {
        "landsat": ["LC08_A"],
        "sentinel2": ["S2B_A"],
        "modis": None,
        "reads": [],
    }

    def answer(key: str, ids: Any = None) -> list[dict[str, Any]]:
        if isinstance(state[key], Exception):
            raise state[key]
        platform = {"platform": "landsat-8"} if key == "landsat" else {}
        wanted = state[key] if ids is None else ids
        return [{"id": i, "properties": platform} for i in wanted]

    def modis_search(bbox: Any, year: int) -> list[dict[str, Any]]:
        if state["modis"] is not None:
            raise state["modis"]
        return [{"year": year}]

    def season(keys: tuple[str, ...]) -> Any:
        def read(items: Any, grids: Any, **kwargs: Any) -> Any:
            state["reads"].append([i["id"] for i in items])
            return {k: _constant(grids, 1.5) for k in keys}, {}

        return read

    def gather(ctx: Any, p: Any, sources: Any, points: Any, *a: Any) -> Any:
        return heat_inputs.Inputs(
            layers={
                k: _constant(points, 3.0 + i)
                for i, k in enumerate(("lcz", "popv", "cdr", "shdi", "imr"))
            },
            land=np.full(points["cells"].x.shape, 100.0),
            ranges=None,
            details={"lcz": "stub"},
        )

    def sources(cls: Any, params: Any, **kw: Any) -> dict[str, ResolvedSource]:
        return {
            part: ResolvedSource(
                source_key=key,
                provider="test",
                source_uri="test",
                identity_sha256=key,
                resolved_at=datetime.now(UTC),
                metadata={"missing_files": []},
            )
            for part, key in cls.source_selector(params).items()
        }

    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader

    monkeypatch.setattr(
        _legacy_heat_files,
        "download_to_file",
        lambda url, dest, **kw: water_archive(dest),
    )
    monkeypatch.setattr(modis, "search", modis_search)
    monkeypatch.setattr(modis, "monthly_day_max", lambda *a, **k: MONTHLY)
    monkeypatch.setattr(UsgsSettings, "credentials", lambda self: None)
    monkeypatch.setattr(landsat, "search", lambda *a: answer("landsat"))
    monkeypatch.setattr(landsat, "items_by_id", lambda ids: answer("landsat", ids))
    monkeypatch.setattr(landsat, "listed_by_usgs", lambda *a: [])
    monkeypatch.setattr(landsat, "missing_from_planetary", lambda *a, **k: [])
    monkeypatch.setattr(sentinel2, "search", lambda *a: answer("sentinel2"))
    monkeypatch.setattr(sentinel2, "items_by_id", lambda *a: answer("sentinel2", a[-1]))
    monkeypatch.setattr(legacy_heat, "landsat_season", season(("lst", "albedo")))
    monkeypatch.setattr(legacy_heat, "sentinel2_season", season(("ndvi", "ndbi")))
    monkeypatch.setattr(_urban_heat_legacy, "gather", gather)
    monkeypatch.setattr(
        UrbanHeatLoader, "resolve_source_with_context", classmethod(sources)
    )
    return state


def water_archive(dest: Path, payload: bytes = b"polygons") -> None:
    """Small ZIP with the same component names as the global download."""
    from zipfile import ZipFile

    with ZipFile(dest, "w") as archive:
        for ext in ("shp", "shx", "dbf"):
            archive.writestr(f"water-polygons-split-4326/water_polygons.{ext}", payload)


__all__ = ["MONTHLY", "offline", "water_archive"]
