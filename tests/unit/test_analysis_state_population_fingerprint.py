"""Tier 2 — the analysis-state fingerprint must see the aggregation lattice.

``AnalysisStateService.compute_fingerprints`` is what decides whether map
layers and indicator results are reported ``current`` or ``stale``. The map's
digest is over the loaders' params as ``apply_resolution`` shapes them; the
``aggregation`` union (the lattice) feeds ``raster_grid_params``, so every change of
it changes the built grid — a project switched onto a different lattice must
not keep reporting ``current`` on cells built from the previous one. The
indicators' digest is over their own params: a lattice change reaches them as
the map's new output, not as a settings change of theirs.

The companion check covers the allocation manifest's citation block: it is
keyed off ``dataset_id`` alone, and only a certification declaring
``expected_crs`` or ``expected_resolution`` has any of it bound to the raster.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.loaders.builtins._population_dataset_registry import (
    get_population_dataset,
)
from ghsci.loaders.builtins._raster_grid_canonical import (
    _unverified_citation_warnings,
)
from ghsci.settings.accessibility import AccessScoresConfig, OpenSpaceConfig
from ghsci.settings.aggregation import (
    CanonicalGridAggregation,
    NativeGridAggregation,
    RegularGridAggregation,
)
from ghsci.settings.sources import SourceSelection
from ghsci.settings.threshold import Threshold
from ghsci.testing import make_population_source, make_project_config

# `compute_fingerprints` is pure over the config and never touches the backend.
_SERVICE = AnalysisStateService(cast(Any, None), cast(Any, None))


def _digests(**sections: Any) -> tuple[str, str]:
    """``(map_layers, indicators)`` for a config with these top-level sections.

    ``make_project_config``'s own ``population=`` kwarg sets *``sources``*
    ``.population`` (the dataset selection), so the ``aggregation`` /
    ``population`` sections have to be substituted directly.
    """
    config = make_project_config().model_copy(update=sections)
    fingerprints = _SERVICE.compute_fingerprints(config)
    return fingerprints.map_layers, fingerprints.indicators


_FISHNET = {"aggregation": RegularGridAggregation()}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("label", "base", "sections"),
    [
        # The lattice switch that motivated this test: same raster, same AOI,
        # different cell geometry and different cell ids.
        (
            "aggregation.method=canonical",
            _FISHNET,
            {"aggregation": CanonicalGridAggregation(method="canonical")},
        ),
        # metric_regular's grain and CRS both change the emitted cells.
        (
            "aggregation.grid_size_m=250",
            _FISHNET,
            {"aggregation": RegularGridAggregation(grid_size_m=250.0)},
        ),
        (
            "aggregation.grid_crs=EPSG:32628",
            _FISHNET,
            {"aggregation": RegularGridAggregation(grid_crs="EPSG:32628")},
        ),
    ],
)
def test_aggregation_change_invalidates_the_map(
    label: str, base: dict[str, Any], sections: dict[str, Any]
) -> None:
    """Any lattice change must move the map_layers digest."""
    baseline_map, baseline_indicators = _digests(**base)
    changed_map, changed_indicators = _digests(**base | sections)

    assert changed_map != baseline_map, (
        f"{label} changed but the map_layers fingerprint did not — the map "
        "would keep reporting 'current' while built on the old grid"
    )
    # Not the indicators' own settings: they see the change as the map's new
    # output (``upstream_generation_changed``), so their digest stays.
    assert changed_indicators == baseline_indicators


@pytest.mark.unit
def test_science_version_and_open_space_invalidate_what_they_change() -> None:
    """Both feed data preparation (`apply_resolution` hands the methodology's
    shape policies to the network loader and the open-space section to its own),
    and neither was hashed, so switching them left both phases "current"."""
    base_map, base_indicators = _digests()

    legacy_map, legacy_indicators = _digests(methodology="legacy_v4_16")
    assert (legacy_map, legacy_indicators) != (base_map, base_indicators)
    assert legacy_map != base_map, "the science version rewrites the network"

    assert legacy_indicators != base_indicators, "and every indicator's rules"

    open_map, open_indicators = _digests(
        open_space=OpenSpaceConfig(threshold=Threshold(enabled=True, value=5000.0))
    )
    assert open_map != base_map
    # The open-space loader's setting, not the indicators': they see its output.
    assert open_indicators == base_indicators


@pytest.mark.unit
def test_the_search_limit_invalidates_indicators_but_not_the_map() -> None:
    """The search limit is seeded into the indicator parameters only: the grid
    and the network do not change, so data preparation stays current."""
    base_map, base_indicators = _digests()

    scored_map, scored_indicators = _digests(
        access_scores=AccessScoresConfig(search_limit_m=2500)
    )

    assert scored_map == base_map
    assert scored_indicators != base_indicators


@pytest.mark.unit
def test_default_sections_keep_the_digest_every_project_already_has() -> None:
    """The sections above are hashed only when not at their default, so adding them
    did not flag every existing project as out of date. Existing projects run
    ``legacy_v0`` (written into their drafts by migration global/0003), the version
    the digest never names; every other version is told apart."""
    from ghsci.indicators.methodology import DEFAULT_METHODOLOGY

    existing = _digests(methodology=DEFAULT_METHODOLOGY)
    explicit_defaults = _digests(
        methodology=DEFAULT_METHODOLOGY,
        open_space=OpenSpaceConfig(),
        access_scores=AccessScoresConfig(),
    )

    assert explicit_defaults == existing
    assert _digests(methodology="legacy_v4_16") != existing


def _population_digests(selection: SourceSelection) -> tuple[str, str]:
    fingerprints = _SERVICE.compute_fingerprints(
        make_project_config(population=selection)
    )
    return fingerprints.map_layers, fingerprints.indicators


@pytest.mark.unit
def test_a_fetch_that_started_returning_other_data_flags_its_projects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GHSL's fetch moved from the 3 arc-second tiles to the native 100 m Mollweide
    ones, and WorldPop's now reaches past the region and mosaics neighbouring
    countries. The config did not change, so without a product revision in the digest
    those projects kept reporting "up to date" on the old data."""
    from ghsci.loaders.builtins import _population_fetch

    ghsl = SourceSelection(
        loader="raster_grid_loader", preset="ghsl_ghs_pop_r2023a", params={}
    )
    worldpop = SourceSelection(
        loader="raster_grid_loader", preset="worldpop_r2025a", params={}
    )
    upload = make_population_source()

    before = {
        name: _population_digests(selection)
        for name, selection in (("ghsl", ghsl), ("worldpop", worldpop), ("up", upload))
    }
    monkeypatch.setattr(
        _population_fetch, "_FETCH_REVISION", {"ghsl": 1, "worldpop": 1}
    )
    original = {
        name: _population_digests(selection)
        for name, selection in (("ghsl", ghsl), ("worldpop", worldpop), ("up", upload))
    }

    assert before["ghsl"] != original["ghsl"], "GHSL projects must show out of date"
    assert before["worldpop"] != original["worldpop"], "WorldPop's clip changed too"
    assert before["up"] == original["up"], "an upload never touches the fetch"


@pytest.mark.unit
def test_an_upload_beside_a_fetch_preset_is_not_versioned_with_the_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loader drops a preset's ``fetch`` whenever ``source_path`` is set, so the
    raster read never came from the fetch: a revision of the fetch must not flag it
    (it did, and would on every future bump)."""
    from ghsci.loaders.builtins import _population_fetch

    beside = SourceSelection(
        loader="raster_grid_loader",
        preset="ghsl_ghs_pop_r2023a",
        params={"source_path": "/uploads/turin.tif"},
    )
    before = _population_digests(beside)
    monkeypatch.setattr(
        _population_fetch, "_FETCH_REVISION", {"ghsl": 99, "worldpop": 99}
    )

    assert _population_digests(beside) == before


@pytest.mark.unit
def test_canonical_lattice_name_is_hashed() -> None:
    """Two canonical configs on different lattices must not share a digest."""
    g1 = _digests(aggregation=CanonicalGridAggregation(method="canonical"))
    other = _digests(
        aggregation=CanonicalGridAggregation(
            method="canonical", active_grid_name="g2_other_lattice"
        )
    )
    assert g1 != other


@pytest.mark.unit
def test_every_builtin_pins_the_crs_and_grain_its_citation_rests_on() -> None:
    """``_population_fetch`` clips each product in its own CRS and never warps it, so
    the CRS holds by contract, and pinning it rejects a raster smuggled in under one of
    these ids in some other projection. CRS *and* grain pinned: the citation is bound."""
    import pyproj

    for dataset_id, crs in {
        "ghs_pop_2023a": "ESRI:54009",
        "ghsl_ghs_pop_r2023a": "ESRI:54009",
        "worldpop_r2025a": "EPSG:4326",
        "worldpop_unadj_2000_2020": "EPSG:4326",
    }.items():
        certification = get_population_dataset(dataset_id)
        assert certification.expected_crs is not None, dataset_id
        assert pyproj.CRS.from_user_input(certification.expected_crs).equals(
            pyproj.CRS.from_user_input(crs)
        ), dataset_id
        assert certification.expected_resolution is not None, dataset_id
        assert _unverified_citation_warnings(certification) == [], dataset_id


@pytest.mark.unit
def test_crs_only_binding_still_flags_the_citation() -> None:
    """CRS alone does not verify a citation, so the warning has to survive it.

    A certification that pins only a CRS separates its product from a file in
    another projection and from nothing else — not from another population product
    at a different grain. Every built-in now pins its grain too (measured on live
    files), so the case is built here rather than found in the registry.
    """
    from dataclasses import replace

    certification = replace(
        get_population_dataset("worldpop_r2025a"), expected_resolution=None
    )

    warnings = _unverified_citation_warnings(certification)
    assert len(warnings) == 1
    assert "worldpop_r2025a" in warnings[0]
    assert "CRS alone" in warnings[0]


@pytest.mark.unit
def test_operator_declared_citation_is_not_flagged() -> None:
    """A ``custom:`` id carries a digest checked against the source bytes, and
    its citation names no provider to misattribute."""
    digest = "a" * 64
    certification = get_population_dataset(f"custom:{digest}")
    assert certification.certification_kind == "operator_declared"
    assert _unverified_citation_warnings(certification) == []


@pytest.mark.parametrize(
    ("aggregation", "moved"),
    [
        (RegularGridAggregation(grid_size_m=100.0), True),
        (CanonicalGridAggregation(method="canonical"), False),
        (
            CanonicalGridAggregation(
                method="canonical", active_grid_name="g1_mollweide_500m"
            ),
            True,
        ),
        (NativeGridAggregation(method="raster_pixels"), False),
    ],
)
def test_only_grids_whose_cells_hold_several_pixels_are_out_of_date_after_reapportioning(
    aggregation: Any, moved: bool
) -> None:
    """Boundary cells are now apportioned by the share of their people the source
    pixels put inside the region. Where a cell IS one source pixel the two shares are
    one number, so only grids whose cells aggregate several pixels changed results,
    and only those report the revision (as a population change, not a setting)."""
    config = make_project_config().model_copy(update={"aggregation": aggregation})
    with_revision = _SERVICE.compute_fingerprints(config)
    without = _SERVICE.compute_fingerprints(config, population_revisions=False)
    assert (with_revision.map_layers != without.map_layers) is moved


@pytest.mark.unit
def test_a_citation_edit_makes_only_the_report_out_of_date() -> None:
    """No loader reads a dataset's citation, so the map and the results stay; the
    report prints it, so the report does not."""
    from ghsci.settings import DatasetMetadata

    config = make_project_config()
    osm = config.sources.osm.model_copy(
        update={
            "metadata": DatasetMetadata(
                title="OSM, retitled", license="ODbL", citations=["OSM, retitled"]
            )
        }
    )
    retitled = config.model_copy(
        update={"sources": config.sources.model_copy(update={"osm": osm})}
    )
    before, after = (_SERVICE.compute_fingerprints(c) for c in (config, retitled))

    assert (after.map_layers, after.indicators) == (
        before.map_layers,
        before.indicators,
    )
    assert after.reports != before.reports
