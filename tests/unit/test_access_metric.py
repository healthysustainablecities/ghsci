"""Which indicators the Analysis page reads through an access view."""

from __future__ import annotations

from uuid import uuid4

from ghsci.api.access_metric import access_keys
from ghsci.api.indicator_service import IndicatorListItem
from ghsci.api.workspace import WorkspaceIndicatorDescriptor, _indicator_descriptor
from ghsci.indicators.access_views import scored_key
from ghsci.indicators.builtins.custom_areas import AREA_MAPS
from ghsci.indicators.builtins.destinations import DESTINATIONS, access_share_slug
from ghsci.indicators.registry import indicator_registry


def _descriptor(slug: str, grain: str) -> WorkspaceIndicatorDescriptor:
    item = IndicatorListItem.model_construct(
        slug=slug,
        name=slug,
        description=None,
        category=None,
        result_grain=grain,
        computation_kind="composite",
        value_type="numeric",
        unit="%",
        aggregation_method=None,
        result_set_id=uuid4(),
        completed_at=None,
        network_mode=None,
    )
    return _indicator_descriptor(item, default_network_mode="walking", raster_url=None)


def test_every_access_slug_has_its_destination() -> None:
    keys = access_keys()
    assert keys["pct_access_500m_bar_score"] == "bar"
    assert keys["area_pop_pct_access_500m_pt_any_score"] == "pt_any"
    assert set(keys.values()) == {d.key for d in DESTINATIONS} | {"pt_any"}
    for slug, key in keys.items():
        assert slug in indicator_registry
        # What the access view route checks before it answers.
        assert access_share_slug(scored_key(key)) in indicator_registry


def test_the_descriptor_carries_the_key() -> None:
    assert _descriptor("pct_access_500m_bar_score", "grid_cell").access_key == "bar"
    assert _descriptor("local_walkability", "grid_cell").access_key is None


def test_only_walkability_opens_the_areas() -> None:
    opening = [
        spec.slug
        for spec in indicator_registry.all_specs()
        if _descriptor(spec.slug, spec.result_grain).opens_areas
    ]
    assert opening == [AREA_MAPS["walkability"]]
