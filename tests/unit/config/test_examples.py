"""Tier 2 — bundled example configs are current-schema by construction.

The Las Palmas web example is the single backend source of truth (consumed by
the web "Open example" flow). These tests guard against the drift that caused
``open_space: Extra inputs are not permitted``: if a future schema change
removes/renames a field the example still sets, construction fails here — in CI
— instead of silently breaking the example in production.
"""

from __future__ import annotations

import pytest

from ghsci.settings.examples import (
    LAS_PALMAS_EXAMPLE_CODENAME,
    las_palmas_example_config,
)
from ghsci.settings.project_config import ProjectConfig


@pytest.mark.unit
def test_las_palmas_example_constructs_and_round_trips() -> None:
    cfg = las_palmas_example_config()
    # Re-validating the dumped form is exactly the apply/draft path; if the
    # example carried a removed field, extra="forbid" would raise here.
    dumped = cfg.model_dump(mode="json", by_alias=True)
    assert ProjectConfig.model_validate(dumped) == cfg


@pytest.mark.unit
def test_las_palmas_example_is_zero_setup_apply_ready() -> None:
    cfg = las_palmas_example_config()
    assert cfg.codename == LAS_PALMAS_EXAMPLE_CODENAME
    # Explicit bbox region (no geocode round-trip needed).
    assert cfg.region.kind == "bounds"
    # Population auto-fetches (GHSL) so the example applies with no upload.
    assert cfg.sources.population.params.get("fetch", {}).get("provider") == "ghsl"
    # OSM is mandatory and present.
    assert cfg.sources.osm.loader == "osm_loader"
    # metric_crs MUST stay unset so the backend auto-picks the region's local UTM
    # (Las Palmas → EPSG:32628). Hardcoding it carries over to a changed region
    # and projects into the wrong zone. (Regression moved here from the frontend
    # TS factory when the example became backend-owned.)
    assert cfg.metric_crs is None


@pytest.mark.unit
def test_open_space_config_is_filter_only_not_taxonomy() -> None:
    """The dropped open_space *taxonomy/cascade* section (the fixed-legacy
    definition) must not return. The only open_space config is the operator-facing
    area filter — so the section, if present, carries nothing but ``threshold``."""
    dumped = las_palmas_example_config().model_dump(mode="json", by_alias=True)
    # The filter section must be present and carry ONLY `threshold` (no taxonomy).
    assert dumped.get("open_space") == {
        "threshold": {"enabled": False, "value": None, "on_missing": "keep"}
    }, f"open_space config must be filter-only; got {dumped.get('open_space')!r}"
    # And the old top-level taxonomy section name must stay dropped.
    assert "open_space_overrides" not in dumped


@pytest.mark.unit
def test_codename_override_is_honoured() -> None:
    cfg = las_palmas_example_config(codename="custom-example")
    assert cfg.codename == "custom-example"
