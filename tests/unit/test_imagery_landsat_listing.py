"""The Landsat names the heat replica reads, and the scenes Planetary Computer lacks."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from ghsci.imagery import landsat, lcz, sentinel2


def _listed(
    name: str, platform: str, path: str, row: str, day: str, tier: str = "T1"
) -> dict[str, Any]:
    """An item as Earth Search and Planetary Computer both list it (Olomouc, 2025)."""
    return {
        "id": name,
        "properties": {
            "platform": platform,
            "landsat:wrs_path": path,
            "landsat:wrs_row": row,
            "landsat:collection_category": tier,
            "landsat:correction": "L2SP",
            "datetime": f"{day}T09:39:17.998886Z",
        },
    }


def test_a_scene_planetary_lacks_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    here = _listed(
        "LC08_L2SP_190025_20250822_02_T1", "landsat-8", "190", "025", "2025-08-22"
    )
    lacking = [
        _listed(
            "LC08_L2SP_190026_20250907_02_T1", "landsat-8", "190", "026", "2025-09-07"
        ),
        _listed(
            "LC08_L2SP_190025_20250907_02_T1", "landsat-8", "190", "025", "2025-09-07"
        ),
    ]
    asked: list[tuple[str, dict[str, Any]]] = []

    def search(
        url: str, body: dict[str, Any], timeout_s: float
    ) -> list[dict[str, Any]]:
        asked.append((url, body))
        return [here, *lacking]

    monkeypatch.setattr(landsat.stac, "search", search)
    found = landsat.missing_from_planetary(
        (17.1, 49.5, 17.4, 49.7), "2025-06-01", "2025-10-01", [here]
    )
    assert found == ["LC08 190/025 2025-09-07", "LC08 190/026 2025-09-07"]
    url, body = asked[0]
    assert url == "https://earth-search.aws.element84.com/v1/search"
    assert body["collections"] == ["landsat-c2-l2"]
    assert body["datetime"] == "2025-06-01T00:00:00Z/2025-10-01T00:00:00Z"


def test_landsat_9_and_tier_2_are_not_counted_as_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = [
        _listed(
            "LC09_L2SP_190025_20250915_02_T1", "landsat-9", "190", "025", "2025-09-15"
        ),
        _listed(
            "LC08_L2SP_190025_20250923_02_T2",
            "landsat-8",
            "190",
            "025",
            "2025-09-23",
            "T2",
        ),
    ]
    monkeypatch.setattr(landsat.stac, "search", lambda *a, **k: listed)
    assert (
        landsat.missing_from_planetary((0, 0, 1, 1), "2025-06-01", "2025-10-01", [])
        == []
    )


def test_public_names_keep_values() -> None:
    assert landsat.NOT_CLEAR == 0b1001_1111
    assert landsat.ST_SCALE == 0.00341802
    assert landsat.ALBEDO_DIVISOR == 1.016
    assert np.isnan(lcz.RANK[0])  # no zone
    assert callable(sentinel2.stored_level)
