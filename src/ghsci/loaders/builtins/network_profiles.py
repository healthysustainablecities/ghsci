"""Versioned, reader-independent OSM street-network profiles.

Each profile has one canonical tag predicate. The same declaration filters
local PBF ways and renders the Overpass-QL expression used by parity tooling,
so two reader-specific approximations cannot drift again.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict


class ExcludeTagRegex(BaseModel):
    """Reject a way when ``tags[key]`` matches ``pattern``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    pattern: str


class NetworkProfileSpec(BaseModel):
    """Canonical tag and direction semantics for one routable network."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    filter_version: str
    required_tags: tuple[str, ...] = ("highway",)
    exclusions: tuple[ExcludeTagRegex, ...]
    bidirectional: bool
    useful_node_tags: tuple[str, ...] = ("highway", "junction", "railway", "ref")
    useful_way_tags: tuple[str, ...] = (
        "access",
        "area",
        "bridge",
        "est_width",
        "highway",
        "junction",
        "landuse",
        "lanes",
        "maxspeed",
        "name",
        "oneway",
        "ref",
        "service",
        "tunnel",
        "width",
    )

    def matches(self, tags: Mapping[str, Any]) -> bool:
        """Return whether an OSM way belongs to this profile."""

        if any(tags.get(key) is None for key in self.required_tags):
            return False
        return not any(
            re.search(rule.pattern, str(tags.get(rule.key, "")))
            for rule in self.exclusions
        )

    @property
    def overpass_filter(self) -> str:
        """Render the equivalent Overpass filter for parity/reference tools."""

        required = "".join(f'["{key}"]' for key in self.required_tags)
        excluded = "".join(
            f'["{rule.key}"!~"{rule.pattern}"]' for rule in self.exclusions
        )
        return required + excluded


def _rules(*items: tuple[str, str]) -> tuple[ExcludeTagRegex, ...]:
    return tuple(ExcludeTagRegex(key=key, pattern=pattern) for key, pattern in items)


NETWORK_PROFILES: dict[str, NetworkProfileSpec] = {
    "ghsci_pedestrian": NetworkProfileSpec(
        filter_version="ghsci-pedestrian-v1",
        bidirectional=True,
        exclusions=_rules(
            ("area", "yes"),
            (
                "highway",
                "motor|proposed|construction|abandoned|platform|raceway",
            ),
            ("foot", "no"),
            ("service", "private"),
            ("access", "private"),
        ),
    ),
    "walking": NetworkProfileSpec(
        filter_version="osmnx-2.1-walk-v1",
        bidirectional=True,
        exclusions=_rules(
            ("area", "yes"),
            ("access", "private"),
            (
                "highway",
                "abandoned|bus_guideway|construction|cycleway|motor|no|planned|"
                "platform|proposed|raceway|razed|rest_area|services",
            ),
            ("foot", "no"),
            ("service", "private"),
            ("sidewalk", "separate"),
            ("sidewalk:both", "separate"),
            ("sidewalk:left", "separate"),
            ("sidewalk:right", "separate"),
        ),
    ),
    "cycling": NetworkProfileSpec(
        filter_version="osmnx-2.1-bike-v1",
        bidirectional=False,
        exclusions=_rules(
            ("area", "yes"),
            ("access", "private"),
            (
                "highway",
                "abandoned|bus_guideway|construction|corridor|elevator|escalator|"
                "footway|motor|no|planned|platform|proposed|raceway|razed|"
                "rest_area|services|steps",
            ),
            ("bicycle", "no"),
            ("service", "private"),
        ),
    ),
    "driving": NetworkProfileSpec(
        filter_version="osmnx-2.1-drive-v1",
        bidirectional=False,
        exclusions=_rules(
            ("area", "yes"),
            ("access", "private"),
            (
                "highway",
                "abandoned|bridleway|bus_guideway|construction|corridor|cycleway|"
                "elevator|escalator|footway|no|path|pedestrian|planned|platform|"
                "proposed|raceway|razed|rest_area|service|services|steps|track",
            ),
            ("motor_vehicle", "no"),
            ("motorcar", "no"),
            (
                "service",
                "alley|driveway|emergency_access|parking|parking_aisle|private",
            ),
        ),
    ),
}


def resolve_profile(profile: str) -> NetworkProfileSpec:
    try:
        return NETWORK_PROFILES[profile]
    except KeyError:
        raise ValueError(
            f"NetworkLoader: unknown street-network profile {profile!r}; "
            f"registered profiles are {sorted(NETWORK_PROFILES)}."
        ) from None


__all__ = [
    "NETWORK_PROFILES",
    "ExcludeTagRegex",
    "NetworkProfileSpec",
    "resolve_profile",
]
