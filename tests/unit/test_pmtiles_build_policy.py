"""Per-layer tile-build policy — how each layer meets tippecanoe's budgets.

Tile budgets are met by CHOOSING A REPRESENTATION, never by silently deleting
analytical features. These tests pin that distinction at the command line
tippecanoe is actually invoked with, because the loss is otherwise invisible: a
build that silently drops the densest population cells still produces a valid
archive that renders beautifully and no longer sums to the region's population.

The contract (see ``FeaturePolicy``): tiles are complete wherever they fit the
budget; over-budget tiles degrade by representation (densest-first thinning
for points) and every emitted feature
keeps its real ``id`` property so hover resolves at every zoom.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.spatial.pmtiles import (
    DEFAULT_TILE_BUILDS,
    TileBuildSpec,
    TippecanoeUnavailableError,
    _publish_revision,
    _require_pmtiles_support,
    _sweep_stale_temps,
    _tippecanoe_command,
    archive_name,
    layer_log_extra,
    published_archives,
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
    # Ids only where the map draws dots (z14); below, the density shading needs
    # positions only. The split pass, not this one, drops the properties.
    assert (spec.minzoom, spec.detail_minzoom, spec.maxzoom) == (9, 14, 14)
    assert "--exclude-all" not in command
    assert "--exclude-all" in _tippecanoe_command(
        executable="tippecanoe",
        source=Path("in.fgb"),
        output=Path("out.pmtiles"),
        spec=spec,
        exclude_all=True,
    )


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
        spec=_spec("sample_point"),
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
    assert payload["operation"] == "sample_point"
    assert payload["duration_ms"] == 9750
    assert payload["stage_seconds"] == {"export": 1.25, "build": 8.5}
    assert payload["output_bytes"] == 59_662_336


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


# ---- archive revisions + generation retention ----


def _archive(directory: Path, slug: str, revision: str | None) -> Path:
    path = directory / archive_name(slug, revision)
    path.write_bytes(b"PMTiles\x03")
    return path


def _files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def test_an_archive_name_carries_its_revision() -> None:
    """The name is what an immutable URL promises the bytes of: new inputs are
    a new name. A plain name is what generations built before revisions hold."""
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


def test_the_plain_archive_can_be_current_again(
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
