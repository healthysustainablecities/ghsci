from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, confloat, conint


class NetworkOptions(BaseModel):
    network_type: Literal["walk", "bike", "drive"] = Field(
        default="walk", description="OSMnx network type to use when fetching streets."
    )
    walk_speed_kmh: confloat(gt=0) = Field(
        default=5.0, description="Walking speed in km/h for time-based thresholds."
    )
    max_travel_time_min: conint(ge=1, le=180) = Field(
        default=15,
        description="Maximum travel time in minutes for neighbourhood computations.",
    )
    max_distance_m: conint(ge=1) = Field(
        default=50, description="Optional distance cap in meters."
    )
