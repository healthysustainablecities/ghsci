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


@pytest.mark.parametrize(
    ("population", "aggregation", "healed"),
    [
        pytest.param(
            {
                "grid_method": "metric_regular",
                "grid_size_m": 250.0,
                "grid_crs": "EPSG:32628",
                "round_value": False,
            },
            None,
            {
                "method": "metric_regular",
                "grid_size_m": 250.0,
                "grid_crs": "EPSG:32628",
            },
            id="metric_regular",
        ),
        # The deleted validator nulled the grain off-metric; the canonical
        # variant does not carry it at all.
        pytest.param(
            {
                "grid_method": "canonical",
                "active_grid_name": "g1_mollweide_100m",
                "grid_size_m": None,
                "grid_crs": None,
            },
            None,
            {"method": "canonical", "active_grid_name": "g1_mollweide_100m"},
            id="canonical_drops_foreign_keys",
        ),
        pytest.param(
            {"grid_method": "raster_pixels"},
            None,
            {"method": "raster_pixels"},
            id="raster_pixels",
        ),
        # ``grid_method`` had a default, so a draft could carry only the grain.
        pytest.param(
            {"grid_size_m": 250.0},
            None,
            {"method": "metric_regular", "grid_size_m": 250.0},
            id="only_a_grain_is_metric",
        ),
        # Old drafts hold ``grid_size_m: null``; the new field is non-optional.
        pytest.param(
            {"grid_method": "metric_regular", "grid_size_m": None},
            None,
            {"method": "metric_regular", "grid_size_m": 100.0},
            id="null_grain_is_the_default",
        ),
        # ``active_grid_name`` was carried-but-unused off-canonical; the strict
        # metric variant would reject it, so the migration drops it.
        pytest.param(
            {"grid_method": "metric_regular", "active_grid_name": "g1_mollweide_100m"},
            None,
            {"method": "metric_regular"},
            id="orphan_lattice_name_dropped",
        ),
        pytest.param(
            {"grid_method": "canonical", "round_value": False},
            {"method": "metric_regular", "grid_size_m": 150.0},
            {"method": "metric_regular", "grid_size_m": 150.0},
            id="existing_aggregation_wins",
        ),
    ],
)
def test_an_old_draft_heals(
    population: dict[str, Any],
    aggregation: dict[str, Any] | None,
    healed: dict[str, Any],
) -> None:
    draft = _old_shaped_draft(population)
    if aggregation is not None:
        draft["aggregation"] = aggregation
    config = ProjectConfig.model_validate(normalize_draft(draft))
    assert config.aggregation.model_dump().items() >= healed.items()
    assert set(config.population.model_dump()) == {"round_value", "threshold"}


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


def test_a_stored_worldpop_variant_is_dropped() -> None:
    """Every WorldPop project ever saved names one; the fetch no longer takes it."""
    fetch = {"provider": "worldpop", "variant": "unconstrained"}
    draft = {"sources": {"population": {"params": {"fetch": fetch}}}}
    healed = normalize_draft(draft)
    assert healed == {
        "sources": {"population": {"params": {"fetch": {"provider": "worldpop"}}}}
    }
    assert normalize_draft({"sources": {"population": None}}) == {
        "sources": {"population": None}
    }
