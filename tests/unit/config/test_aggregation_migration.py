"""Tier 2 — the population→aggregation grid-knob move heals stored drafts.

The lattice knobs (``grid_method`` / ``grid_size_m`` / ``grid_crs`` /
``active_grid_name``) moved from ``population`` to the top-level
``aggregation`` discriminated union. ``normalize_draft`` carries the first
key *move* rule (earlier rules are drops only): every stored draft and
immutable snapshot written before the move must validate again, without its
bytes being rewritten, and without the migration hiding genuinely malformed
input.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from ghsci.settings import ProjectConfig
from ghsci.settings.draft import normalize_draft, project_config_from_stored_json
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit


def _old_shaped_draft(population: dict[str, Any]) -> dict[str, Any]:
    """A pre-move draft: no ``aggregation`` key, grid knobs under population."""
    draft = make_project_config().model_dump(mode="json")
    draft.pop("aggregation")
    draft["population"] = population
    return draft


def test_metric_regular_draft_heals() -> None:
    config = ProjectConfig.model_validate(
        normalize_draft(
            _old_shaped_draft(
                {
                    "grid_method": "metric_regular",
                    "grid_size_m": 250.0,
                    "grid_crs": "EPSG:32628",
                    "round_value": False,
                }
            )
        )
    )
    assert config.aggregation.method == "metric_regular"
    assert config.aggregation.grid_size_m == 250.0
    assert config.aggregation.grid_crs == "EPSG:32628"
    assert set(config.population.model_dump()) == {"round_value", "threshold"}


def test_canonical_draft_heals_and_drops_foreign_keys() -> None:
    config = ProjectConfig.model_validate(
        normalize_draft(
            _old_shaped_draft(
                {
                    "grid_method": "canonical",
                    "active_grid_name": "g1_mollweide_100m",
                    # The deleted validator nulled the grain off-metric; the
                    # canonical variant does not carry it at all.
                    "grid_size_m": None,
                    "grid_crs": None,
                }
            )
        )
    )
    assert config.aggregation.method == "canonical"
    assert config.aggregation.active_grid_name == "g1_mollweide_100m"


def test_raster_pixels_draft_heals() -> None:
    config = ProjectConfig.model_validate(
        normalize_draft(_old_shaped_draft({"grid_method": "raster_pixels"}))
    )
    assert config.aggregation.method == "raster_pixels"


def test_partial_draft_with_only_a_grain_defaults_to_metric() -> None:
    """``grid_method`` had a default, so a draft could carry only the grain."""
    config = ProjectConfig.model_validate(
        normalize_draft(_old_shaped_draft({"grid_size_m": 250.0}))
    )
    assert config.aggregation.method == "metric_regular"
    assert config.aggregation.grid_size_m == 250.0


def test_null_grain_falls_to_the_variant_default() -> None:
    """Old drafts hold ``grid_size_m: null``; the new field is non-optional."""
    config = ProjectConfig.model_validate(
        normalize_draft(
            _old_shaped_draft({"grid_method": "metric_regular", "grid_size_m": None})
        )
    )
    assert config.aggregation.grid_size_m == 100.0


def test_orphan_lattice_name_under_metric_is_dropped() -> None:
    """``active_grid_name`` was carried-but-unused off-canonical; the strict
    metric variant would reject it, so the migration drops it."""
    config = ProjectConfig.model_validate(
        normalize_draft(
            _old_shaped_draft(
                {
                    "grid_method": "metric_regular",
                    "active_grid_name": "g1_mollweide_100m",
                }
            )
        )
    )
    assert config.aggregation.method == "metric_regular"


def test_existing_aggregation_section_wins_over_stale_population_keys() -> None:
    draft = _old_shaped_draft({"grid_method": "canonical", "round_value": False})
    draft["aggregation"] = {"method": "metric_regular", "grid_size_m": 150.0}
    config = ProjectConfig.model_validate(normalize_draft(draft))
    assert config.aggregation.method == "metric_regular"
    assert config.aggregation.grid_size_m == 150.0


def test_snapshot_json_is_migrated_without_being_rewritten() -> None:
    stored = json.dumps(
        _old_shaped_draft(
            {"grid_method": "canonical", "active_grid_name": "g1_mollweide_100m"}
        )
    )
    config = project_config_from_stored_json(stored)
    assert config.aggregation.method == "canonical"
    # The immutable stored bytes still carry the pre-move shape.
    assert '"grid_method": "canonical"' in stored
    assert '"aggregation"' not in stored


def test_garbage_grid_method_still_fails_loudly() -> None:
    """The migration relocates keys; it must not launder a bad value."""
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(
            normalize_draft(_old_shaped_draft({"grid_method": "hexagons"}))
        )


def test_malformed_population_section_passes_through_untouched() -> None:
    draft = _old_shaped_draft({})
    draft["population"] = "not-a-dict"
    normalize_draft(draft)
    assert draft["population"] == "not-a-dict"
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(draft)
