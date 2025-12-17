from __future__ import annotations

from ghsci.api.models import DataType, ParameterSchema
from ghsci.spatial.indicators.registry import indicator


@indicator(
    id="population_density_ratio",
    name="Population Density Ratio",
    description=(
        "Example indicator depending on population_per_sqkm; scales density by a ratio."
    ),
    input_layers={},  # uses prerequisite output instead
    parameters={
        "ratio": ParameterSchema(
            type="number",
            title="Scaling ratio",
            description="Multiply the prerequisite population density by this factor.",
            required=False,
            default=1.0,
        )
    },
    output_type=DataType.RASTER,
    output_format="geotiff",
    category="Demographics",
    tags=["example", "dependency"],
    prerequisites=["population_per_sqkm"],
)
def compute_population_density_ratio(layers: dict, ctx, ratio: float = 1.0, **kwargs):
    base = getattr(ctx, "prereqs", {}).get("population_per_sqkm")
    if base is None:
        raise ValueError(
            "Prerequisite 'population_per_sqkm' result not found in ctx.prereqs."
        )

    result = base.astype("float32")
    result.name = "population_density_ratio"
    result.attrs["units"] = "people (scaled)"
    return result
