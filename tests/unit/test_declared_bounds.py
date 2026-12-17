"""Numeric limits declared on parameter fields, in one table.

No statement runs when a declared bound is dropped, so neither coverage nor the
kernel tests notice, yet a zero sampling interval or a negative buffer would
reach the computation.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from ghsci.indicators.builtins.accessibility import (
    DensityProducerParams,
    DistanceProducerParams,
)
from ghsci.loaders.builtins.network import NetworkLoaderParams
from ghsci.loaders.builtins.region import RegionLoaderParams
from ghsci.settings.accessibility import SamplePointsConfig
from ghsci.settings.street_network import StreetNetworkConfig
from ghsci.storage.interfaces.user_usage import UserStorageUsage

_BOUNDS: list[tuple[type[BaseModel], str, float]] = [
    (DistanceProducerParams, "accessibility_distance_m", 0),
    (DensityProducerParams, "density_buffer_m", 0),
    (NetworkLoaderParams, "connection_threshold", 0),
    (RegionLoaderParams, "buffer_quad_segs", 0),
    (SamplePointsConfig, "interval_m", 0),
    (StreetNetworkConfig, "intersection_count_tolerance_m", 0),
    (UserStorageUsage, "total_bytes", -1),
]


@pytest.mark.parametrize(
    ("model", "field", "value"), _BOUNDS, ids=lambda v: getattr(v, "__name__", str(v))
)
def test_the_first_value_past_a_bound_is_refused(
    model: type[BaseModel], field: str, value: float
) -> None:
    with pytest.raises(ValidationError) as caught:
        model.model_validate({field: value})
    refused = {e["loc"][0]: e["type"] for e in caught.value.errors() if e["loc"]}
    assert refused.get(field, "").startswith("greater_than")
