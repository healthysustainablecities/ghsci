"""The methodology switch: resolution, freezing, and settings drift."""

from __future__ import annotations

import typing

import pytest
from pydantic import ValidationError

from ghsci.indicators.methodology import (
    _POLICIES,
    DEFAULT_METHODOLOGY,
    MethodologyPolicy,
    resolve_methodology,
)
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit


def test_only_two_methodologies() -> None:
    assert set(_POLICIES) == {"legacy_v0", "legacy_v4_16"}
    with pytest.raises(ValidationError):
        make_project_config(methodology="v1")


def test_unknown_version_raises_naming_known_ones() -> None:
    with pytest.raises(ValueError, match="legacy_v0"):
        resolve_methodology("v2")


def test_the_stamping_sentinel_is_not_the_product_default() -> None:
    """``DEFAULT_METHODOLOGY`` and ``ProjectConfig.methodology``'s default are
    two different facts that happen to have started life equal.

    ``DEFAULT_METHODOLOGY`` names the version whose result sets carry NO
    ``methodology`` key, so that pre-versioning rows stayed byte-identical and
    an ABSENT key means ``legacy_v0`` by definition. It is a statement about
    history and can never move: re-pointing it at another version would silently
    reinterpret every result set ever written under v0 as that version's, and stop
    stamping the version on the rows that actually need it.

    ``ProjectConfig.methodology``'s default is a statement about what a NEW
    project should compute. It moved to ``legacy_v4_16`` (2026-10) and back to
    ``legacy_v0`` (2026-11, ADR 0021), so today the two are equal again.

    They look like the same constant and are not, so this pins the invariant
    that only one of them is allowed to change.
    """
    from ghsci.settings import ProjectConfig

    assert DEFAULT_METHODOLOGY == "legacy_v0", (
        "DEFAULT_METHODOLOGY is the stamping sentinel, not the product "
        "default — moving it rewrites the meaning of every historical "
        "result set that omitted the key"
    )
    # The config default has moved away from the sentinel and back (ADR 0021),
    # which is exactly what this test exists to allow.
    assert ProjectConfig.model_fields["methodology"].default == "legacy_v0"


def test_settings_literal_matches_resolvable_versions() -> None:
    """ProjectConfig.methodology's Literal and the policy table must never
    drift: a version selectable in config must resolve, and every resolvable
    version must be selectable."""
    from ghsci.settings import ProjectConfig

    annotation = ProjectConfig.model_fields["methodology"].annotation
    literal_versions = set(typing.get_args(annotation))
    resolvable = set()
    for version in literal_versions:
        assert isinstance(resolve_methodology(version), MethodologyPolicy)
        resolvable.add(version)
    # And nothing resolvable is hidden from config: probing the two known
    # names is exact as long as this test names them all.
    assert literal_versions == {"legacy_v0", "legacy_v4_16"} == resolvable


def test_open_space_entry_geometry_is_tunable_and_published_by_default() -> None:
    """The 20 m sampling interval and the 30 m street gate are methodology
    parameters, not kernel trivia, so they live on the policy where a
    deployment can find and change them.

    Both versions ship the published values. The 30 m gate in particular is
    load-bearing and easy to mistake for slop: a road CENTRELINE never
    coincides with a park boundary, so it is the published allowance for that
    offset.
    """
    for version in ("legacy_v0", "legacy_v4_16"):
        policy = resolve_methodology(version)
        assert policy.open_space_entry_interval_m == 20.0
        assert policy.open_space_network_gate_m == 30.0


def test_legacy_v4_16_is_legacy_v0_plus_the_rules_aligned_so_far() -> None:
    """The legacy GHSCI 4.16 parity version starts from ``legacy_v0`` and changes
    one measured rule per parity step. Each step adds its field here, so the list
    of differences is the list of rules aligned with legacy so far."""
    from dataclasses import asdict

    v0 = asdict(resolve_methodology("legacy_v0"))
    legacy = asdict(resolve_methodology("legacy_v4_16"))
    differences = {k: legacy[k] for k in legacy if legacy[k] != v0[k]}
    assert differences == {
        "version": "legacy_v4_16",
        "population_border_cells": "whole",
        "grid_point_ownership": "legacy_predicates",
        "population_density_integer": True,
        "network_construction": "legacy_directed_fold",
        "network_dangle_prune_fraction": 0.5,
        "intersection_candidates": "recounted_degree",
        "region_buffer_quad_segs": 8,
        "dedup_junctions": True,
        "origin_excluded_highways": ("trunk", "trunk_link"),
        "origin_integer_offsets": True,
        "origin_open_space_surface": "all_areas",
        "snap_to_self_loops": True,
        "destination_leg_capped": True,
        "destination_osm_model": "legacy",
        "large_open_space_strict": True,
        "gtfs_headway_model": "legacy",
        "gtfs_default_time_window": ("07:00:00", "19:00:00"),
        "absent_category_score": "nan",
        "grid_access_from_sample_points": True,
        "grid_cell_min_inside": 0.1,
        "regional_mean_missing_cells": "count_weight",
        "region_sample_points": "analysed_cells",
        "region_intersections": "touching_cells",
        "region_area": "planar",
        "cell_area": "planar",
        "cell_bounds": "lattice",
    }
    # ghsci's own street-network build and intersection rule under legacy_v0.
    policy = resolve_methodology("legacy_v0")
    assert policy.network_construction == "bidirectional"
    assert policy.network_dangle_prune_fraction is None
    assert policy.intersection_candidates == "stored_street_count"
    assert policy.region_buffer_quad_segs == 16
    # Origins on every street, at the exact distance.
    assert policy.origin_excluded_highways == ()
    assert policy.origin_integer_offsets is False
    assert policy.origin_open_space_surface == "public"
    assert policy.snap_to_self_loops is False
    assert policy.destination_leg_capped is False
    assert policy.destination_osm_model == "ghsci"
    assert policy.large_open_space_strict is False
    assert policy.gtfs_headway_model == "gtfs_kit"
    assert policy.gtfs_default_time_window is None
    assert policy.absent_category_score == "zero"
    assert policy.grid_cell_min_inside is None
    assert policy.regional_mean_missing_cells == "leave_out"
    assert policy.cell_area == "geodesic"
    assert policy.cell_bounds == "footprint"
    assert policy.grid_access_from_sample_points is False


def test_trunk_origins_are_excluded_only_where_the_network_records_highways() -> None:
    """The exclusion reads the ``highway`` column, which only the legacy fold writes."""
    for version in ("legacy_v0", "legacy_v4_16"):
        policy = resolve_methodology(version)
        if policy.origin_excluded_highways:
            assert policy.network_construction == "legacy_directed_fold", version


def test_no_policy_row_prunes_or_recounts_without_the_fold() -> None:
    """Dead ends are dropped from the folded graph and the intersection recount reads
    its degrees, so neither means anything on ghsci's own bidirectional build."""
    for version in ("legacy_v0", "legacy_v4_16"):
        policy = resolve_methodology(version)
        folded = policy.network_construction == "legacy_directed_fold"
        if policy.network_dangle_prune_fraction is not None:
            assert folded, version
        if policy.intersection_candidates == "recounted_degree":
            assert folded, version


def test_each_preset_sets_grid_point_ownership() -> None:
    """A point on the edge two grid cells share is counted once by default and by
    legacy GHSCI's predicates under ``legacy_v4_16``."""
    assert resolve_methodology("legacy_v0").grid_point_ownership == "one_owner"
    assert resolve_methodology("legacy_v4_16").grid_point_ownership == (
        "legacy_predicates"
    )
