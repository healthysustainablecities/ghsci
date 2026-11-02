"""Per-layer tile-build policy — how each layer meets tippecanoe's budgets.

Tile budgets are met by CHOOSING A REPRESENTATION, never by silently deleting
analytical features. These tests pin that distinction at the command line
tippecanoe is actually invoked with, because the loss is otherwise invisible: a
build that silently drops the densest population cells still produces a valid
archive that renders beautifully and no longer sums to the region's population.

The contract (see ``FeaturePolicy``): tiles are complete wherever they fit the
budget; over-budget tiles degrade by representation (aggregate blocks for the
grid pyramid, densest-first thinning for points) and every emitted feature
keeps its real ``id`` property so hover resolves at every zoom.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from ghsci.spatial.pmtiles import (
    DEFAULT_TILE_BUILDS,
    MAX_CONCURRENT_LAYER_BUILDS,
    PYRAMID_DIVISOR,
    PYRAMID_NATIVE_Z,
    TileBuildSpec,
    TippecanoeUnavailableError,
    _publish_revision,
    _require_pmtiles_support,
    _sweep_stale_temps,
    _tippecanoe_command,
    archive_name,
    layer_log_extra,
    published_archives,
    pyramid_block_m,
)

pytestmark = [pytest.mark.unit]

_DROP_FLAGS = ("--drop-densest-as-needed", "--extend-zooms-if-still-dropping")

# What a pyramid stage must pass: its input was already aggregated to fit, so
# tippecanoe's own ceilings stay lifted and nothing may be dropped. The first
# two lift the per-tile ceilings; --drop-rate=1 disarms point thinning, which
# is independent of any ceiling. Asserting only the ceilings is how a layer
# once shipped as "complete" while showing 863 of 33,598 points at z10.
_NO_LOSS_FLAGS = ("--no-feature-limit", "--no-tile-size-limit", "--drop-rate=1")


def _command(spec: TileBuildSpec, **kwargs) -> list[str]:
    return _tippecanoe_command(
        executable="tippecanoe",
        source=Path("in.fgb"),
        output=Path("out.pmtiles"),
        spec=spec,
        **kwargs,
    )


def _spec(type_slug: str) -> TileBuildSpec:
    [spec] = [s for s in DEFAULT_TILE_BUILDS if s.type_slug == type_slug]
    return spec


def test_grid_cells_build_as_a_pyramid_with_no_stage_losses() -> None:
    """Grid overview zooms are fed pre-aggregated blocks, so no tippecanoe
    stage may drop anything: a dropped block tears a visible hole in the
    choropleth, and a dropped native cell deletes people from the map.

    Measured on Rome (268,270 cells): coalescing instead of aggregating cannot
    work — merged features keep their vertices, so the z7 tile bottoms out at
    3.4 MB over any budget and tippecanoe exits 100.
    """
    spec = _spec("grid_cell")
    assert spec.feature_policy == "pyramid"
    command = _command(spec, zoom_range=(7, 7))
    assert not [flag for flag in _DROP_FLAGS if flag in command]
    assert [flag for flag in _NO_LOSS_FLAGS if flag not in command] == []
    # A block smaller than a pixel is still a block: the dynamic route serves
    # it, so the archive must carry it rather than fold it into a square.
    assert "--no-tiny-polygon-reduction" in command
    # Shared cell borders must simplify consistently or seams flicker.
    assert "--detect-shared-borders" in command
    # The budget is met by aggregation at export, never by a byte ceiling.
    assert not any(flag.startswith("--maximum-tile-bytes") for flag in command)


def test_pyramid_blocks_track_tile_span_and_native_switch_is_city_independent() -> None:
    """Block side halves per zoom (fixed ~4 px on screen), which is what makes
    the worst tile city-size independent; native cells take over at a zoom
    where a 100 m grid fits any tile (z12 tile span ≈ 7.7 km ⇒ ≈3.7k cells)."""
    assert PYRAMID_DIVISOR == 128
    assert PYRAMID_NATIVE_Z == 12
    for zoom in range(0, PYRAMID_NATIVE_Z - 1):
        assert pyramid_block_m(zoom) == pytest.approx(2 * pyramid_block_m(zoom + 1))
    assert pyramid_block_m(0) == pytest.approx(40_075_016.686 / 128)


def test_sample_points_are_complete_wherever_the_budget_allows() -> None:
    """Indicator results are painted per sample point, so the old cartographic
    thinning (863 of 33,598 points at z10, flagged complete) must stay
    disarmed: ``--drop-rate=1`` is the flag that actually fixes it, and it is
    independent of any ceiling.

    What changed from the historical no-limits policy: an explicit per-tile
    byte budget. Measured on Rome (442,538 points), no-limits shipped 11.3 MB
    wire bytes PER TILE at every zoom z0-z9; with the budget, tiles are
    byte-identical from z13 up and over-budget low zooms thin densest-first —
    eliding only points hidden under other points, keeping sparse fringes
    whole.
    """
    spec = _spec("sample_point")
    assert spec.feature_policy == "adaptive_drop"
    command = _command(spec)
    assert "--drop-densest-as-needed" in command
    assert "--drop-rate=1" in command
    assert f"--maximum-tile-bytes={spec.max_tile_bytes}" in command
    # The budget replaces the blanket ceiling lifts — they must NOT reappear.
    assert "--no-tile-size-limit" not in command
    assert "--no-feature-limit" not in command
    # The zoom range is fixed by the spec; extending it re-introduces drops.
    assert "--extend-zooms-if-still-dropping" not in command


def test_the_drop_policy_is_per_layer_and_reaches_the_command() -> None:
    """Guards the assertions above against passing vacuously: the flags DO
    appear when a spec asks for them, so their absence elsewhere is a policy
    decision this test can see, not a command builder that never emits them.

    Uses a stand-in slug rather than a real layer, so that flipping any real
    layer's policy can never make this guard describe a layer that is no longer
    droppable.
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


def test_zoom_range_override_narrows_a_pyramid_stage() -> None:
    """Pyramid stages build one zoom each; the override must reach the command
    without touching the spec (whose range the manifest metadata records)."""
    command = _command(_spec("grid_cell"), zoom_range=(5, 5))
    assert "--minimum-zoom=5" in command
    assert "--maximum-zoom=5" in command


def test_stale_staged_temps_are_swept_but_published_archives_survive(
    tmp_path: Path,
) -> None:
    """A timed-out build leaves multi-MB staged temps behind (observed: a 75 MB
    ``.fgb`` plus journals); the next build must reclaim them without ever
    touching a published archive."""
    published = tmp_path / "grid_cell.pmtiles"
    published.write_bytes(b"PMTiles\x03")
    stale = [
        tmp_path / ".grid_cell-deadbeef.fgb",
        tmp_path / ".sample_point-deadbeef.pmtiles",
        tmp_path / ".sample_point-deadbeef.pmtiles-journal",
        tmp_path / ".grid_cell-deadbeef.z7.fgb",
        tmp_path / ".grid_cell-deadbeef.revision",
    ]
    for path in stale:
        path.write_bytes(b"x")

    _sweep_stale_temps(tmp_path)

    assert published.exists()
    assert not [path for path in stale if path.exists()]


def test_layer_metrics_actually_survive_the_structured_log_formatter() -> None:
    """The build's per-layer metrics must use field names the JSON formatter
    keeps. ``STRUCTURED_LOG_FIELDS`` is a whitelist that drops unknown
    ``extra=`` keys silently — no error, no output — so a typo or a new field
    name produces log records carrying nothing but the event, which is exactly
    what London's build emitted. Format a real record and read the values back.
    """
    import json
    import logging

    from ghsci.observability import JsonLogFormatter

    extra = layer_log_extra(
        spec=_spec("grid_cell"),
        export_s=1.25,
        build_s=8.5,
        archive_bytes=59_662_336,
    )
    record = logging.LogRecord(
        name="ghsci.spatial.pmtiles",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="PMTiles layer built",
        args=(),
        exc_info=None,
    )
    record.__dict__.update(extra)

    payload = json.loads(JsonLogFormatter().format(record))

    assert payload["event"] == "pmtiles_layer_built"
    assert payload["operation"] == "grid_cell"
    assert payload["duration_ms"] == 9750
    assert payload["stage_seconds"] == {"export": 1.25, "build": 8.5}
    assert payload["output_bytes"] == 59_662_336


def test_layer_builds_are_capped_so_peaks_do_not_stack() -> None:
    """Each in-flight layer holds a DuckDB export and a tippecanoe process, and
    the build shares the machine with the indicator computation that started
    it. The cap is what keeps three metro-scale peaks from landing at once."""
    assert MAX_CONCURRENT_LAYER_BUILDS < len(DEFAULT_TILE_BUILDS)


def test_a_tippecanoe_too_old_for_pmtiles_is_named_not_swallowed(tmp_path) -> None:
    """A production box ran tippecanoe 1.36.0, which accepts
    ``--output=x.pmtiles`` and then fails inside the run. That surfaced as a
    generic subprocess error, was swallowed as an optional-layer failure, and
    left every layer of every project on dynamic MVT — a 36.7 MB, 11.7 s tile at
    z8 on a 1.38M-cell region — with nothing but a log line to say why. Checked
    up front, the cause has a name."""
    fake = tmp_path / "tippecanoe"
    fake.write_text("#!/bin/sh\necho 'tippecanoe v1.36.0' >&2\n")
    fake.chmod(0o755)

    with pytest.raises(TippecanoeUnavailableError, match="cannot write"):
        _require_pmtiles_support(str(fake))


def test_a_modern_tippecanoe_passes_the_preflight(tmp_path) -> None:
    fake = tmp_path / "tippecanoe"
    fake.write_text("#!/bin/sh\necho 'tippecanoe v2.79.0' >&2\n")
    fake.chmod(0o755)

    _require_pmtiles_support(str(fake))  # must not raise


def test_an_unreadable_version_banner_does_not_block_a_working_box(tmp_path) -> None:
    """Refusing on an unparseable banner would take down deployments whose
    tippecanoe is fine; let the run fail on its own terms instead."""
    fake = tmp_path / "tippecanoe"
    fake.write_text("#!/bin/sh\necho 'custom build' >&2\n")
    fake.chmod(0o755)

    _require_pmtiles_support(str(fake))  # must not raise


# ---- bake keying + generation retention ----


def _archive(directory: Path, slug: str, revision: str | None) -> Path:
    path = directory / archive_name(slug, revision)
    path.write_bytes(b"PMTiles\x03")
    return path


def _files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def test_only_a_baked_archive_carries_a_revision_in_its_name() -> None:
    """The name is what an immutable URL promises the bytes of. Geometry never
    changes within a generation, so it keeps one name; derived data gets a new
    one every time it is derived."""
    assert archive_name("network", None) == "network.pmtiles"
    assert archive_name("grid_cell", "0123456789ab") == "grid_cell.0123456789ab.pmtiles"


def test_publishing_a_revision_keeps_the_one_it_replaces_and_nothing_older(
    tmp_path: Path,
) -> None:
    """One predecessor is the floor, as for whole generations: a client holding
    the manifest from before a publish keeps requesting its URL until it
    refetches. Anything older — and the staged pointer — is gone."""
    a, b, c = "a" * 12, "b" * 12, "c" * 12
    for revision in (a, b, c):
        _archive(tmp_path, "grid_cell", revision)
        _publish_revision(tmp_path, "grid_cell", revision)

    assert published_archives(tmp_path) == {"grid_cell": c}
    assert _files(tmp_path) == [
        f"grid_cell.{b}.pmtiles",
        f"grid_cell.{c}.pmtiles",
        "grid_cell.revision",
    ]


def test_returning_to_an_earlier_revision_repoints_without_a_rebuild(
    tmp_path: Path,
) -> None:
    """Results can come back (a parameter toggled and toggled again): the old
    archive is still on disk, so it becomes current again."""
    a, b = "a" * 12, "b" * 12
    for revision in (a, b, a):
        _archive(tmp_path, "grid_cell", revision)
        _publish_revision(tmp_path, "grid_cell", revision)

    assert published_archives(tmp_path) == {"grid_cell": a}
    assert [n for n in _files(tmp_path) if n.endswith(".pmtiles")] == [
        f"grid_cell.{a}.pmtiles",
        f"grid_cell.{b}.pmtiles",
    ]


def test_with_nothing_to_bake_the_plain_archive_is_current_again(
    tmp_path: Path,
) -> None:
    plain = _archive(tmp_path, "grid_cell", None)
    revision = "a" * 12
    _archive(tmp_path, "grid_cell", revision)
    _publish_revision(tmp_path, "grid_cell", revision)
    assert published_archives(tmp_path) == {"grid_cell": revision}

    _publish_revision(tmp_path, "grid_cell", None)

    assert published_archives(tmp_path) == {"grid_cell": None}
    assert plain.exists()


def test_a_crash_between_archive_and_pointer_leaves_readers_on_the_old_one(
    tmp_path: Path,
) -> None:
    """The pointer is written last. An archive no pointer names yet is not
    published; the next publish clears it out if it was an orphan."""
    old, orphan = "a" * 12, "f" * 12
    _archive(tmp_path, "grid_cell", old)
    _publish_revision(tmp_path, "grid_cell", old)

    _archive(tmp_path, "grid_cell", orphan)  # built, then the process died

    assert published_archives(tmp_path) == {"grid_cell": old}

    new = "b" * 12
    _archive(tmp_path, "grid_cell", new)
    _publish_revision(tmp_path, "grid_cell", new)
    assert not (tmp_path / archive_name("grid_cell", orphan)).exists()


def test_publishing_one_layer_never_touches_another_layers_revisions(
    tmp_path: Path,
) -> None:
    keep = "a" * 12
    _archive(tmp_path, "sample_point", keep)
    _publish_revision(tmp_path, "sample_point", keep)

    for revision in ("b" * 12, "c" * 12, "d" * 12):
        _archive(tmp_path, "grid_cell", revision)
        _publish_revision(tmp_path, "grid_cell", revision)

    assert published_archives(tmp_path) == {"grid_cell": "d" * 12, "sample_point": keep}


def test_prune_keeps_current_plus_previous_generation(tmp_path: Path) -> None:
    """keep=2 is the serving floor: the API reads the PREVIOUS generation
    while a rebuild is in flight, so current + one predecessor survive and
    everything older is deleted (with sizes reported)."""
    import os as _os

    from ghsci.spatial.pmtiles import _prune_old_generations

    tiles = tmp_path / "tiles"
    for i, name in enumerate(["gen-old", "gen-mid", "gen-prev", "gen-cur"]):
        d = tiles / name
        d.mkdir(parents=True)
        (d / "layer.pmtiles").write_bytes(b"x" * 10)
        _os.utime(d, (1000 + i, 1000 + i))

    dirs, size = _prune_old_generations(tiles, current="gen-cur", keep=2)
    assert dirs == 2 and size == 20
    assert sorted(p.name for p in tiles.iterdir()) == ["gen-cur", "gen-prev"]

    # Idempotent + safe on missing root.
    assert _prune_old_generations(tiles, current="gen-cur", keep=2) == (0, 0)
    assert _prune_old_generations(tmp_path / "absent", current="x") == (0, 0)


def test_prune_never_deletes_the_current_generation_even_if_old(
    tmp_path: Path,
) -> None:
    import os as _os

    from ghsci.spatial.pmtiles import _prune_old_generations

    tiles = tmp_path / "tiles"
    for i, name in enumerate(["gen-current-but-old", "gen-a", "gen-b", "gen-c"]):
        d = tiles / name
        d.mkdir(parents=True)
        _os.utime(d, (1000 + i, 1000 + i))

    _prune_old_generations(tiles, current="gen-current-but-old", keep=2)
    assert (tiles / "gen-current-but-old").is_dir()


# ---- the bake never claims what it did not check ----


class _Backend:
    """Minimal stand-in for the project backend's discovery surface."""

    def __init__(self, slugs: object) -> None:
        self._slugs = slugs
        self.feature = self

    def baked_indicator_slugs(self, type_slug: str) -> tuple[str, ...]:
        if isinstance(self._slugs, Exception):
            raise self._slugs
        return self._slugs  # type: ignore[return-value]


def _bake_spec(bake: bool) -> TileBuildSpec:
    grid = _spec("grid_cell")
    return grid if bake else dataclasses.replace(grid, bake_indicators=False)


def test_no_bakeable_indicators_is_an_answer_not_a_failure() -> None:
    """A project that has computed nothing yet bakes nothing, quietly."""
    from ghsci.spatial.pmtiles import bakeable_slugs

    assert bakeable_slugs(_Backend(()), _bake_spec(bake=True)) == ()
    # A layer that never bakes does not even ask.
    assert (
        bakeable_slugs(_Backend(RuntimeError("must not be called")), _bake_spec(False))
        == ()
    )


def test_discovery_failure_is_raised_not_reported_as_none() -> None:
    """The bug behind the 2026-09-11 map: a cancelled discovery query was
    swallowed and the archive's manifest then stated the project had no
    bakeable indicators. Downstream that is indistinguishable from the truth,
    and below the native zoom it paints one cell's value over a whole block.
    Failing here costs one layer its archive; guessing cost the map its
    meaning."""
    from ghsci.spatial.pmtiles import bakeable_slugs

    boom = RuntimeError("canceling statement due to user request")
    with pytest.raises(RuntimeError, match="canceling statement"):
        bakeable_slugs(_Backend(boom), _bake_spec(bake=True))


def test_the_cap_keeps_the_metrics_the_picker_lists_first() -> None:
    """The archive holds at most ``MAX_BAKED_INDICATORS`` columns. Taking the first
    that many by NAME let nine ``grid_dest_count_*`` maps push the access maps and
    population density out of the archive, onto the slower dynamic route. The cap
    now follows the picker: topic, then label, so what is left out is what sits
    furthest down the list; a slug no published metric shows comes last."""
    from ghsci.indicators import builtins  # noqa: F401
    from ghsci.indicators.metrics import published_metrics
    from ghsci.spatial.pmtiles import MAX_BAKED_INDICATORS, bakeable_slugs

    picker = [
        g.slug for m in published_metrics() for g in m.grains if g.grain == "grid_cell"
    ]
    assert len(picker) > MAX_BAKED_INDICATORS
    discovered = (*sorted(picker), "zz_unpublished")
    baked = bakeable_slugs(_Backend(discovered), _bake_spec(bake=True))

    assert baked == tuple(picker[:MAX_BAKED_INDICATORS])
    for headline in (
        "pct_access_500m_fresh_food_market_score",
        "pct_access_500m_pt_any_score",
        "population_per_sqkm",
    ):
        assert headline in baked
    assert "zz_unpublished" not in baked
