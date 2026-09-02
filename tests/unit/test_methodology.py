"""The methodology switch: resolution, freezing, and settings drift."""

from __future__ import annotations

import typing

import pytest

from ghsci.indicators.methodology import (
    DEFAULT_METHODOLOGY,
    MethodologyPolicy,
    resolve_methodology,
)

pytestmark = pytest.mark.unit


def test_default_is_legacy_v0_and_reproduces_the_pre_review_pipeline() -> None:
    policy = resolve_methodology(DEFAULT_METHODOLOGY)
    assert policy.version == "legacy_v0"
    # Every science switch OFF: the frozen baseline.
    assert policy.connector_charging is False
    assert policy.offset_unit_scaling is False
    assert policy.max_snap_m is None
    assert policy.component_min_nodes is None
    assert policy.edge_intersection_truncation is False
    assert policy.dedup_junctions is False
    assert policy.gtfs_coverage_gate is None
    assert policy.entrance_first is False
    assert policy.all_origin_grid is False


def test_v1_switches_every_reviewed_correction_on() -> None:
    policy = resolve_methodology("v1")
    assert policy.version == "v1"
    assert policy.connector_charging is True
    assert policy.offset_unit_scaling is True
    assert policy.max_snap_m == 500.0
    assert policy.component_min_nodes == 20
    assert policy.edge_intersection_truncation is True
    assert policy.dedup_junctions is True
    assert policy.gtfs_coverage_gate == 0.8
    assert policy.entrance_first is True
    assert policy.all_origin_grid is True


def test_unknown_version_raises_naming_known_ones() -> None:
    with pytest.raises(ValueError, match="legacy_v0"):
        resolve_methodology("v2")


def test_policy_is_frozen() -> None:
    policy = resolve_methodology("v1")
    with pytest.raises(AttributeError):
        policy.connector_charging = False  # type: ignore[misc]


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
    assert literal_versions == {"legacy_v0", "v1"} == resolvable
