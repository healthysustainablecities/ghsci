"""Per-layer tile-build policy — what tippecanoe is allowed to discard.

Tile budgets are met by CHOOSING A REPRESENTATION, never by dropping analytical
features. These tests pin that distinction at the command line tippecanoe is
actually invoked with, because the loss is otherwise invisible: a build that
silently drops the densest population cells still produces a valid archive that
renders beautifully and no longer sums to the region's population.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.spatial.pmtiles import (
    DEFAULT_TILE_BUILDS,
    TileBuildSpec,
    _tippecanoe_command,
)

pytestmark = [pytest.mark.unit]

_DROP_FLAGS = ("--drop-densest-as-needed", "--extend-zooms-if-still-dropping")


def _command(spec: TileBuildSpec) -> list[str]:
    return _tippecanoe_command(
        executable="tippecanoe",
        source=Path("in.fgb"),
        output=Path("out.pmtiles"),
        spec=spec,
    )


def _spec(type_slug: str) -> TileBuildSpec:
    [spec] = [s for s in DEFAULT_TILE_BUILDS if s.type_slug == type_slug]
    return spec


def test_population_cells_are_never_dropped() -> None:
    """Every grid cell carries a share of the region's population, so discarding
    the densest ones to fit a tile budget deletes people from the map.

    Omitting ``--drop-densest-as-needed`` is NOT sufficient — tippecanoe drops to
    stay under its own 500 KB / 200k-feature per-tile ceiling regardless — so the
    ceilings must be lifted explicitly. Measured on Las Palmas (33,072 cells), the
    previous build discarded 23,700 cells at z8 and 18,002 at z10.
    """
    spec = _spec("grid_cell")
    assert spec.feature_policy == "complete"
    command = _command(spec)
    assert not [flag for flag in _DROP_FLAGS if flag in command]
    assert "--no-feature-limit" in command
    assert "--no-tile-size-limit" in command


def test_the_drop_policy_is_per_layer_and_reaches_the_command() -> None:
    """Guards the assertion above against passing vacuously: the flags DO appear
    when a spec asks for them, so their absence for grid_cell is a policy
    decision this test can see, not a command builder that never emits them."""
    droppable = TileBuildSpec(
        "sample_point", minzoom=0, maxzoom=14, feature_policy="drop_densest"
    )
    command = _command(droppable)
    assert all(flag in command for flag in _DROP_FLAGS)
    # A droppable layer keeps tippecanoe's ceilings — that IS how it drops.
    assert "--no-tile-size-limit" not in command


def test_zoom_bounds_reach_the_command() -> None:
    """The archive's zoom range is what the manifest advertises back to the
    client, so the built range must be the requested one."""
    command = _command(TileBuildSpec("network", minzoom=2, maxzoom=11))
    assert "--minimum-zoom=2" in command
    assert "--maximum-zoom=11" in command
