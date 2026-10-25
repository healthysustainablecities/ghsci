"""Tier 2 — bundled example configs are current-schema by construction.

The Las Palmas web example is the single backend source of truth (consumed by
the web "Open example" flow). These tests guard against the drift that caused
``open_space: Extra inputs are not permitted``: if a future schema change
removes/renames a field the example still sets, construction fails here — in CI
— instead of silently breaking the example in production.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.bundled_data import resolve_source_locator
from ghsci.settings.accessibility import SamplePointsConfig
from ghsci.settings.examples import (
    LAS_PALMAS_CODENAME,
    las_palmas_template,
)
from ghsci.settings.project_config import ProjectConfig


@pytest.mark.unit
def test_example_config_carries_no_install_absolute_path() -> None:
    """THE deploy-stability invariant: the serialized example must not embed
    the install directory anywhere. An absolute install path changes with
    every immutable release, which made the example's freshness fingerprint
    churn per deploy — a false "results are out of date" after every merge
    to main. Locators (``package://ghsci.loaders.data/<name>``) are the
    stable form; resolution happens at the apply/read boundary."""
    import json
    import sysconfig

    import ghsci

    dump = json.dumps(las_palmas_template().model_dump(mode="json"))
    install_root = str(Path(ghsci.__file__).resolve().parent)
    assert install_root not in dump
    assert (sysconfig.get_paths()["purelib"] or "site-packages") not in dump
    # region, population, GTFS, the report's two boundary layers and photographs
    assert dump.count("package://ghsci.loaders.data/") == 7


@pytest.mark.unit
def test_las_palmas_example_constructs_and_round_trips() -> None:
    cfg = las_palmas_template()
    # Re-validating the dumped form is exactly the apply/draft path; if the
    # example carried a removed field, extra="forbid" would raise here.
    dumped = cfg.model_dump(mode="json", by_alias=True)
    assert ProjectConfig.model_validate(dumped) == cfg


@pytest.mark.unit
def test_las_palmas_example_is_apply_ready() -> None:
    """The example keeps published non-OSM inputs and auto-fetches a complete
    provider PBF for the canonical network path."""
    cfg = las_palmas_template()
    assert cfg.codename == LAS_PALMAS_CODENAME
    # Exact legacy urban_study_region polygon, shipped as package data —
    # referenced by its STABLE locator, not the release-local absolute path
    # (an absolute path churns the config fingerprint every deploy → false
    # "results out of date").
    assert cfg.region.kind == "file"
    assert (
        cfg.region.path
        == "package://ghsci.loaders.data/las_palmas_urban_study_region.geojson"
    )
    assert Path(str(resolve_source_locator(cfg.region.path))).is_file()
    # 1600 m — the GHSCI default. Edge-effect only: origins are clipped back to
    # the unbuffered region, and the in-region network is buffer-invariant
    # (verified by re-deriving at 1600 m and 5000 m: identical nodes, edges,
    # and length).
    assert cfg.region.buffer_m == 1600.0
    # Legacy analysis CRS — buffers/areas match the published geometry.
    # (Las-Palmas-specific pin; NEW projects should leave metric_crs unset.)
    assert cfg.metric_crs is not None
    assert cfg.metric_crs.id == "EPSG:5635"
    assert cfg.street_network.profile == "ghsci_pedestrian"
    # Published-methodology sample-point filter set (origin count parity;
    # without these the origin set runs ~27 % over the published 33.6k and
    # within-city z-scores shift).
    assert cfg.sample_points.clip_to_grid_cells is True
    assert cfg.sample_points.dedup_coincident is True
    assert cfg.sample_points.exclude_open_space is True
    # Explicit in the example, NOT inherited: the default is off, because
    # accessibility is a property of location rather than of habitation. The
    # example reproduces published v0 numbers, whose origin set is gated.
    assert cfg.sample_points.origin_pop_threshold.enabled is True
    assert cfg.sample_points.origin_pop_threshold.value == 1.0
    assert SamplePointsConfig().origin_pop_threshold.enabled is False
    # Population: Mode A on the bundled GHS-POP R2022A tile — the published
    # study's own product (v2's raster-exact values still run ~6 % above the
    # published table because legacy lost population to resampling).
    pop_path = cfg.sources.population.params["source_path"]
    assert pop_path.endswith("las_palmas_ghs_pop_e2020_r2022a.tif")
    assert Path(str(resolve_source_locator(pop_path))).is_file()
    assert "fetch" not in cfg.sources.population.params
    assert cfg.sources.population.preset is None
    # OSM is mandatory: Mode B resolves a complete Geofabrik extract.
    assert cfg.sources.osm.loader == "osm_loader"
    assert "source_path" not in cfg.sources.osm.params
    assert cfg.sources.osm.params["osm_extract_source"] == "Geofabrik"
    # GTFS: the published study's own Guaguas feed, bundled; representative
    # date inside the legacy analysis window (20230405-20230605).
    assert len(cfg.sources.gtfs) == 1
    gtfs_path = cfg.sources.gtfs[0].params["source_path"]
    assert gtfs_path.endswith("las_palmas_gtfs_guaguas_20230222.zip")
    assert Path(str(resolve_source_locator(gtfs_path))).is_file()
    assert cfg.sources.gtfs[0].params["representative_date"] == "20230419"
    # Same TEMPORAL REDUCTION as the legacy run: headway averaged over the
    # weekdays of the legacy config's 20230405-20230605 window (end-exclusive),
    # measured across its 07:00-19:00 ``analysis_period`` — not a single day at
    # the TCQSM AM peak. Restores the legacy stop count (788) and the <=20 min
    # frequent-stop count (448) exactly.
    #
    # The band is stated EXPLICITLY, not as a named vocabulary member: 07:00-19:00
    # is one project's number, not a published standard, so it belongs here and not
    # in the shared ``gtfs_vocab`` taxonomy.
    assert cfg.sources.gtfs[0].params["date_range"] == ["20230405", "20230605"]
    assert cfg.sources.gtfs[0].params["time_window"] == {
        "start": "07:00:00",
        "end": "19:00:00",
    }


@pytest.mark.unit
def test_las_palmas_example_says_its_numbers_move_with_the_map() -> None:
    """It fetches the latest map, so its numbers change when the map is
    refreshed. Its description says so and points to the pinned reference run
    instead of offering a figure to cite."""
    from ghsci.settings.examples import las_palmas_2025_reference_template

    description = las_palmas_template().description
    assert description is not None
    assert "latest OpenStreetMap" in description
    assert "numbers move" in description
    assert las_palmas_2025_reference_template().name in description


@pytest.mark.unit
def test_example_assets_are_the_sandbox_allowlist() -> None:
    """The allowlist contains exactly the example's bundled file inputs,
    the report's boundary layers and photographs included.

    This example's OSM is provider-selected and therefore must not broaden the
    local-file sandbox allowlist; the reference run's map is in it as one of that
    example's own inputs.
    """
    from ghsci.bundled_data import example_asset_paths

    cfg = las_palmas_template()
    allowlist = example_asset_paths()

    def resolved(locator: str) -> Path:
        return Path(str(resolve_source_locator(locator))).resolve()

    assert resolved(cfg.region.path) in allowlist
    assert cfg.sources.osm.params == {"osm_extract_source": "Geofabrik"}
    assert resolved(cfg.sources.population.params["source_path"]) in allowlist
    assert resolved(cfg.sources.gtfs[0].params["source_path"]) in allowlist
    for layer in cfg.reporting.boundary_layers.values():
        assert resolved(layer.path) in allowlist
    for image in (cfg.reporting.cover_image, cfg.reporting.introduction_image):
        assert image is not None and resolved(image.path) in allowlist
    # This example's seven files, and the five only the reference run reads (its
    # region, map, population, timetable and urban centre). Nothing else.
    assert len(allowlist) == 12


@pytest.mark.unit
def test_open_space_config_is_filter_only_not_taxonomy() -> None:
    """The dropped open_space *taxonomy/cascade* section (the fixed-legacy
    definition) must not return. The only open_space config is the operator-facing
    area filter — so the section, if present, carries nothing but ``threshold``."""
    dumped = las_palmas_template().model_dump(mode="json", by_alias=True)
    # The filter section must be present and carry ONLY `threshold` (no taxonomy).
    assert dumped.get("open_space") == {
        "threshold": {"enabled": False, "value": None, "on_missing": "keep"}
    }, f"open_space config must be filter-only; got {dumped.get('open_space')!r}"
    # And the old top-level taxonomy section name must stay dropped.
    assert "open_space_overrides" not in dumped


@pytest.mark.unit
def test_codename_override_is_honoured() -> None:
    cfg = las_palmas_template(codename="custom-example")
    assert cfg.codename == "custom-example"
