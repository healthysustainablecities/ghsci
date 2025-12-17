from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, conint


class PopulationOptions(BaseModel):
    year: conint(ge=1970, le=2020) = Field(
        default=2020, description="Population raster year."
    )
    resolution: Literal["3ss", "30ss"] = Field(
        default="3ss", description="GHS-POP arc-second resolution."
    )
    dataset: Literal["GHS-POP"] = Field(
        default="GHS-POP", description="Population dataset identifier."
    )
