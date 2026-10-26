"""Typed street-network intent and canonical PBF filter profiles."""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import ValidationError

from ghsci.loaders.builtins.network_profiles import (
    NETWORK_PROFILES,
    resolve_profile,
)
from ghsci.orchestration import validate_static_apply_config
from ghsci.settings import StreetNetworkConfig
from ghsci.settings.serialization import (
    project_config_from_yaml,
    project_config_to_yaml,
)
from ghsci.settings.street_network import NetworkProfile
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.testing import make_project_config

_LEGACY_PEDESTRIAN_FILTER = (
    '["highway"]["area"!~"yes"]'
    '["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]'
    '["foot"!~"no"]["service"!~"private"]["access"!~"private"]'
)


@pytest.mark.unit
def test_registry_keys_match_profile_literal() -> None:
    assert set(NETWORK_PROFILES) == set(get_args(NetworkProfile))


@pytest.mark.unit
def test_resolve_profile_raises_on_unknown() -> None:
    with pytest.raises(ValueError, match="unknown street-network profile"):
        resolve_profile("flying")


@pytest.mark.unit
def test_ghsci_profile_renders_published_filter_exactly() -> None:
    profile = NETWORK_PROFILES["ghsci_pedestrian"]
    assert profile.overpass_filter == _LEGACY_PEDESTRIAN_FILTER
    assert profile.bidirectional is True
    assert profile.filter_version == "ghsci-pedestrian-v1"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("tags", "matches"),
    [
        ({"highway": "residential"}, True),
        ({"highway": "cycleway"}, True),
        ({"highway": "motorway"}, False),
        ({"highway": "footway", "foot": "no"}, False),
        ({"highway": "service", "service": "private"}, False),
        ({"highway": "path", "access": "private"}, False),
        ({"highway": "pedestrian", "area": "yes"}, False),
        ({"amenity": "school"}, False),
    ],
)
def test_ghsci_profile_predicate(tags: dict[str, str], matches: bool) -> None:
    assert NETWORK_PROFILES["ghsci_pedestrian"].matches(tags) is matches


@pytest.mark.unit
def test_builtin_profiles_are_versioned_and_direction_explicit() -> None:
    assert NETWORK_PROFILES["walking"].filter_version == "osmnx-2.1-walk-v1"
    assert NETWORK_PROFILES["walking"].bidirectional is True
    assert NETWORK_PROFILES["cycling"].bidirectional is False
    assert NETWORK_PROFILES["driving"].bidirectional is False


@pytest.mark.unit
@pytest.mark.parametrize(
    ("profile", "osmnx_network_type"),
    [("walking", "walk"), ("cycling", "bike"), ("driving", "drive")],
)
def test_vendored_profiles_match_the_pinned_osmnx_filters(
    profile: str, osmnx_network_type: str
) -> None:
    """An OSMnx upgrade must explicitly version any changed profile semantics."""

    from osmnx._overpass import _get_network_filter

    assert NETWORK_PROFILES[profile].overpass_filter == _get_network_filter(
        osmnx_network_type
    )


@pytest.mark.unit
def test_profiles_retain_exactly_the_pinned_osmnx_graph_tags() -> None:
    """Same elements must yield the same graph attributes, not only topology."""

    import osmnx as ox

    for profile in NETWORK_PROFILES.values():
        assert list(profile.useful_node_tags) == ox.settings.useful_tags_node
        assert list(profile.useful_way_tags) == ox.settings.useful_tags_way


@pytest.mark.unit
def test_config_defaults_are_canonical_pbf_osmnx() -> None:
    config = StreetNetworkConfig()
    assert config.profile == "ghsci_pedestrian"
    assert config.simplify is True
    assert config.intersection_count_tolerance_m == 12.0
    assert "reader" not in StreetNetworkConfig.model_fields
    assert "overpass_date" not in StreetNetworkConfig.model_fields


@pytest.mark.unit
@pytest.mark.parametrize(
    "removed",
    [
        "reader",
        "overpass_date",
        "overpass_max_age_days",
        "edge_filter_overrides",
        "overpass_filter_override",
        "network_type",
        "network_overrides",
        "target_crs",
        "intersection_tolerance_m",
    ],
)
def test_config_rejects_removed_reader_and_legacy_keys(removed: str) -> None:
    with pytest.raises(ValidationError):
        StreetNetworkConfig(**{removed: "obsolete"})


@pytest.mark.unit
def test_intersection_count_tolerance_validation() -> None:
    assert (
        StreetNetworkConfig(
            intersection_count_tolerance_m=None
        ).intersection_count_tolerance_m
        is None
    )
    assert (
        StreetNetworkConfig(
            intersection_count_tolerance_m=20.0
        ).intersection_count_tolerance_m
        == 20.0
    )
    for bad in (0.0, -5.0):
        with pytest.raises(ValidationError):
            StreetNetworkConfig(intersection_count_tolerance_m=bad)


@pytest.mark.unit
def test_config_yaml_round_trip() -> None:
    config = make_project_config(
        street_network=StreetNetworkConfig(
            profile="cycling", pedestrian_sample_model="grid", retain_all=True
        )
    )
    restored = project_config_from_yaml(project_config_to_yaml(config))
    assert restored.street_network.profile == "cycling"
    assert restored.street_network.pedestrian_sample_model == "grid"
    assert restored.street_network.retain_all is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "profile", ["ghsci_pedestrian", "walking", "cycling", "driving"]
)
def test_apply_accepts_every_registered_profile(profile: str) -> None:
    config = make_project_config(street_network=StreetNetworkConfig(profile=profile))
    validate_static_apply_config(config)


@pytest.mark.unit
def test_pedestrian_sample_model_rejects_unknown_value() -> None:
    with pytest.raises(ValidationError):
        StreetNetworkConfig(pedestrian_sample_model="hexagon")


@pytest.mark.unit
def test_legacy_origin_key_is_migrated_but_never_serialized() -> None:
    config = StreetNetworkConfig.model_validate(
        {"origin_model": "street_sample_points"}
    )
    assert config.pedestrian_sample_model == "network"
    assert "origin_model" not in config.model_dump()


@pytest.mark.unit
def test_builder_defaults_and_fallback_invariant() -> None:
    config = StreetNetworkConfig()
    assert config.builder_backend == "columnar_v1"
    assert config.fallback_to_legacy_on_compatibility_error is False
    with pytest.raises(ValidationError, match="requires builder_backend='columnar_v1'"):
        StreetNetworkConfig(
            builder_backend="legacy_osmnx_xml",
            fallback_to_legacy_on_compatibility_error=True,
        )
    enabled = StreetNetworkConfig(
        fallback_to_legacy_on_compatibility_error=True,
    )
    assert enabled.fallback_to_legacy_on_compatibility_error is True


@pytest.mark.unit
def test_apply_rejects_geographic_metric_crs() -> None:
    from ghsci.settings import CRSReference

    config = make_project_config(metric_crs=CRSReference(id="EPSG:4326"))
    with pytest.raises(
        UnresolvableConfigError, match="projected \\(metric\\) CRS"
    ) as refused:
        validate_static_apply_config(config)

    # The region (a bounds box at 0–0.5°E, 0–0.5°N) is in the config, so the refusal
    # names its UTM zone. It no longer recommends Web Mercator, which stretches
    # distances away from the equator and is refused at run time.
    message = str(refused.value)
    assert "EPSG:32631" in message
    assert "3857" not in message
    assert refused.value.context == {
        "error_code": "metric_crs_invalid",
        "suggested_crs": "EPSG:32631",
    }


@pytest.mark.unit
def test_apply_rejects_geographic_metric_crs_for_a_region_read_at_run_time() -> None:
    """A file or place region is read only at run time, so no zone is named here;
    the refusal still says what to do."""
    from ghsci.settings import CRSReference
    from ghsci.settings.region import RegionFromPlace

    config = make_project_config(
        region=RegionFromPlace(query="Turin", osm_type="relation", osm_id=44880),
        metric_crs=CRSReference(id="EPSG:4326"),
    )
    with pytest.raises(UnresolvableConfigError, match="UTM zone") as refused:
        validate_static_apply_config(config)

    assert "3857" not in str(refused.value)
    assert refused.value.context == {"error_code": "metric_crs_invalid"}


@pytest.mark.unit
def test_apply_accepts_projected_metric_crs() -> None:
    from ghsci.settings import CRSReference

    config = make_project_config(metric_crs=CRSReference(id="EPSG:32628"))
    validate_static_apply_config(config)
