"""Tier 2 — pure helpers of the indicators route."""

from __future__ import annotations

import pytest

from ghsci.api.routes.indicators import _draft_profile_or_default
from ghsci.settings import StreetNetworkConfig


@pytest.mark.unit
def test_draft_profile_used_when_valid() -> None:
    draft = {"name": "x", "street_network": {"profile": "cycling"}}
    assert _draft_profile_or_default(draft) == "cycling"


@pytest.mark.unit
@pytest.mark.parametrize(
    "draft",
    [
        None,  # no draft saved
        {},  # no street_network section
        {"street_network": "walking"},  # section is not an object
        {"street_network": {}},  # no profile key
        {"street_network": {"profile": "hoverboard"}},  # unregistered profile
        {"street_network": {"profile": 7}},  # wrong type
    ],
)
def test_draft_profile_falls_back_to_config_default(draft: object) -> None:
    assert (
        _draft_profile_or_default(draft)  # type: ignore[arg-type]
        == StreetNetworkConfig().profile
    )
