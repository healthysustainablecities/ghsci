"""Tier 2 — the analysis-state fingerprint must see the aggregation lattice.

``AnalysisStateService.compute_fingerprints`` is what decides whether map
layers and indicator results are reported ``current`` or ``stale``. It hashes a
hand-listed set of config sections; the ``aggregation`` union (the lattice) and
``population.round_value`` both feed ``apply_resolution.raster_grid_params``,
so every one of those changes the built grid — a project switched onto a
different lattice must not keep reporting ``current`` on cells built from the
previous one.

The payload's rule is *what ingestion consumes*, which cuts both ways:
``population.threshold`` must stay out. It is a client-side map filter that
``apply_resolution`` explicitly excludes from the loader params, so the grid is
built complete regardless — hashing it would make a display toggle force a full
re-apply. Both directions are pinned below.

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
from ghsci.settings.aggregation import (
    CanonicalGridAggregation,
    RegularGridAggregation,
)
from ghsci.settings.population import PopulationConfig
from ghsci.settings.threshold import Threshold
from ghsci.testing import make_project_config

# `compute_fingerprints` is pure over the config and never touches the backend.
_SERVICE = AnalysisStateService(cast(Any, None))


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
        # Rounding changes the stamped value, so it changes the data.
        (
            "population.round_value=True",
            {},
            {"population": PopulationConfig(round_value=True)},
        ),
    ],
)
def test_aggregation_or_value_change_invalidates_the_map(
    label: str, base: dict[str, Any], sections: dict[str, Any]
) -> None:
    """Any lattice or value-knob change must move the map_layers digest."""
    baseline_map, baseline_indicators = _digests(**base)
    changed_map, changed_indicators = _digests(**base | sections)

    assert changed_map != baseline_map, (
        f"{label} changed but the map_layers fingerprint did not — the map "
        "would keep reporting 'current' while built on the old grid"
    )
    # The indicator payload embeds the map payload, so it has to move too.
    assert changed_indicators != baseline_indicators


@pytest.mark.unit
def test_display_threshold_does_not_invalidate_the_map() -> None:
    """``threshold`` is display-only, so it must NOT move either digest.

    ``apply_resolution.raster_grid_params`` spreads the population section with
    ``exclude={"threshold"}`` and the resolver strips a stale ``threshold`` out
    of ``sources.population.params`` as well, so no value of it can reach the
    loader — the grid is always built complete and the filter is applied
    client-side on ``population_total``. Hashing it would invalidate a correct,
    complete build every time an operator moved a display slider, forcing a full
    re-ingest for a change that cannot alter a single stored cell.
    """
    off = _digests(population=PopulationConfig(threshold=Threshold()))
    on = _digests(
        population=PopulationConfig(threshold=Threshold(enabled=True, value=25.0))
    )

    assert on == off, (
        "a display-only threshold moved the fingerprint — a map filter toggle "
        "would now force a full re-apply"
    )


@pytest.mark.unit
def test_identical_aggregation_config_is_stable() -> None:
    """The digest is a change detector, not a nonce — equal configs, equal hash."""
    assert _digests(
        aggregation=CanonicalGridAggregation(method="canonical")
    ) == _digests(aggregation=CanonicalGridAggregation(method="canonical"))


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
@pytest.mark.parametrize("dataset_id", ["ghsl_ghs_pop_r2023a", "worldpop_r2025a"])
def test_fetched_presets_pin_the_crs_the_fetcher_guarantees(dataset_id: str) -> None:
    """Both fetch-backed presets must pin EPSG:4326.

    ``_population_fetch`` documents that it ALWAYS returns a local EPSG:4326
    GeoTIFF clipped to the AOI — GHSL tiles are ``_4326_3ss`` and are mosaicked
    without a warp, WorldPop is window-clipped without one. So 4326 holds by
    contract, and pinning it costs nothing while rejecting a raster smuggled in
    under one of these ids in some other projection.
    """
    import pyproj

    certification = get_population_dataset(dataset_id)
    assert certification.expected_crs is not None
    assert pyproj.CRS.from_user_input(certification.expected_crs).equals(
        pyproj.CRS.from_user_input("EPSG:4326")
    )


@pytest.mark.unit
@pytest.mark.parametrize("dataset_id", ["ghsl_ghs_pop_r2023a", "worldpop_r2025a"])
def test_crs_only_binding_still_flags_the_citation(dataset_id: str) -> None:
    """CRS alone does not verify a citation, so the warning has to survive it.

    Both presets arrive as 4326 by contract, so a CRS check separates them from a
    Mollweide file and from nothing else — not from each other, and not from any
    other 4326 population product at a different grain. Until
    ``expected_resolution`` is pinned the manifest must keep saying so.
    """
    certification = get_population_dataset(dataset_id)
    assert certification.expected_resolution is None

    warnings = _unverified_citation_warnings(certification)
    assert len(warnings) == 1
    assert dataset_id in warnings[0]
    assert "CRS alone" in warnings[0]


@pytest.mark.unit
def test_resolution_bound_builtin_citation_is_not_flagged() -> None:
    """``ghs_pop_2023a`` pins CRS *and* grain, so its citation is bound."""
    certification = get_population_dataset("ghs_pop_2023a")
    assert certification.expected_crs is not None
    assert certification.expected_resolution is not None
    assert _unverified_citation_warnings(certification) == []


@pytest.mark.unit
def test_operator_declared_citation_is_not_flagged() -> None:
    """A ``custom:`` id carries a digest checked against the source bytes, and
    its citation names no provider to misattribute."""
    digest = "a" * 64
    certification = get_population_dataset(f"custom:{digest}")
    assert certification.certification_kind == "operator_declared"
    assert _unverified_citation_warnings(certification) == []
