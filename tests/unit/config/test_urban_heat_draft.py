"""Stored heat settings from before the legacy methods heal on read."""

from __future__ import annotations

import pytest

from ghsci.settings.draft import normalize_draft

pytestmark = pytest.mark.unit


def test_old_heat_draft_heals() -> None:
    draft = normalize_draft(
        {
            "urban_heat": {
                "season": "fixed",
                "season_start_month": 6,
                "scale_m": 1000,
                "normalisation": "min_max",
                "min_land_share": 0.5,
                "year": 2024,
            }
        }
    )
    assert draft["urban_heat"] == {"year": 2024}
