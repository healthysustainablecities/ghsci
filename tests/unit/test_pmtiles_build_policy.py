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

# What a "complete" build must pass. The first two lift tippecanoe's per-tile
# ceilings; the third disarms its point-thinning default, which is independent of
# any ceiling and which the first two do not touch. Asserting only the ceilings is
# how a layer shipped as "complete" while showing 863 of 33,598 points at z10.
_COMPLETE_FLAGS = ("--no-feature-limit", "--no-tile-size-limit", "--drop-rate=1")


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
    assert [flag for flag in _COMPLETE_FLAGS if flag not in command] == []


def test_sample_points_are_never_dropped() -> None:
    """Indicator results are painted per sample point, so a point dropped to fit a
    tile budget is a missing observation — the same argument as grid cells, and it
    applies harder to points: a polygon shrinks toward sub-pixel with zoom, but a
    point renders at a fixed ``circle-radius``, so a missing one is visibly missing
    at EVERY zoom.

    Measured on Las Palmas (33,598 points): 863 points at z10, 2,154 at z11, 5,381
    at z12 — the zooms a city is actually viewed at — reaching all 33,598 only at
    z14.

    ``--drop-rate=1`` is the flag that actually fixes this, and it is why
    ``_COMPLETE_FLAGS`` exists: switching the policy from ``drop_densest`` to
    ``complete`` changed NOTHING on its own, because point thinning is a separate
    mechanism from the per-tile ceilings. A rebuild produced a byte-identical-sized
    archive and the exact same 863/2,154/5,381.
    """
    spec = _spec("sample_point")
    assert spec.feature_policy == "complete"
    command = _command(spec)
    assert not [flag for flag in _DROP_FLAGS if flag in command]
    assert [flag for flag in _COMPLETE_FLAGS if flag not in command] == []


def test_the_drop_policy_is_per_layer_and_reaches_the_command() -> None:
    """Guards the assertions above against passing vacuously: the flags DO appear
    when a spec asks for them, so their absence for grid_cell and sample_point is a
    policy decision this test can see, not a command builder that never emits them.

    Uses a stand-in slug rather than a real layer, so that flipping any real layer's
    policy can never make this guard describe a layer that is no longer droppable.
    """
    droppable = TileBuildSpec(
        "droppable_stand_in", minzoom=0, maxzoom=14, feature_policy="drop_densest"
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
