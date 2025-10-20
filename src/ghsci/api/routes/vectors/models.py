"""Pydantic models for vector tile API endpoints."""

from typing import Dict, List, Optional

from pydantic import BaseModel, Field, validator
from shapely.geometry import box


class VectorTileRequest(BaseModel):
    """Request model for vector tile endpoints."""

    path: str = Field(..., description="Path to vector dataset")
    layer: Optional[str] = Field(None, description="Layer name in MVT")
    crs: str = Field("EPSG:4326", description="CRS for bbox filtering")
    keep: Optional[List[str]] = Field(None, description="List of attributes to keep")

    @validator("keep", pre=True)
    def validate_keep(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            # Split by comma and filter out empty strings
            return [attr.strip() for attr in v.split(",") if attr.strip()]
        if isinstance(v, list):
            return [str(attr).strip() for attr in v if str(attr).strip()]
        return None


class GeoJSONRequest(BaseModel):
    """Request model for GeoJSON endpoints."""

    path: str = Field(..., description="Path to vector dataset")
    west: Optional[float] = Field(None, ge=-180, le=180)
    south: Optional[float] = Field(None, ge=-90, le=90)
    east: Optional[float] = Field(None, ge=-180, le=180)
    north: Optional[float] = Field(None, ge=-90, le=90)
    crs: str = Field("EPSG:4326", description="Output CRS")
    target_crs: Optional[str] = Field(
        None, deprecated=True, description="Deprecated alias for crs"
    )
    limit: Optional[int] = Field(
        50000, ge=1, le=200000, description="Max features to return"
    )

    @validator("crs", always=True)
    def handle_deprecated_target_crs(cls, v, values):
        """Handle deprecated target_crs field by migrating to crs."""
        if "target_crs" in values and values["target_crs"] is not None:
            return values["target_crs"]
        return v

    @validator("east")
    def east_greater_than_west(cls, v, values):
        if "west" in values and values["west"] is not None and v is not None:
            if v <= values["west"]:
                raise ValueError("east must be greater than west")
        return v

    @validator("north")
    def north_greater_than_south(cls, v, values):
        if "south" in values and values["south"] is not None and v is not None:
            if v <= values["south"]:
                raise ValueError("north must be greater than south")
        return v


class BoundsRequest(BaseModel):
    """Request model for bounds endpoints."""

    path: str = Field(..., description="Path to vector dataset")
    crs: str = Field("EPSG:4326", description="Output CRS")
    target_crs: Optional[str] = Field(
        None, deprecated=True, description="Deprecated alias for crs"
    )

    @validator("crs", always=True)
    def handle_deprecated_target_crs(cls, v, values):
        """Handle deprecated target_crs field by migrating to crs."""
        if "target_crs" in values and values["target_crs"] is not None:
            return values["target_crs"]
        return v


class BoundsResponse(BaseModel):
    """Response model for bounds."""

    west: Optional[float]
    south: Optional[float]
    east: Optional[float]
    north: Optional[float]


class TileBounds(BaseModel):
    """Tile bounding box."""

    west: float
    south: float
    east: float
    north: float

    def to_shapely_box(self):
        """Convert to shapely box geometry."""
        return box(self.west, self.south, self.east, self.north)


class VectorFeature(BaseModel):
    """Individual vector feature."""

    geometry: dict = Field(..., description="GeoJSON geometry object")
    properties: dict = Field(default_factory=dict, description="Feature properties")


class VectorLayer(BaseModel):
    """Vector layer specification."""

    name: str
    features: List[VectorFeature]


class StatsRequest(BaseModel):
    """Request model for data analysis endpoints."""

    path: str = Field(..., description="Path to vector dataset")
    attribute: str = Field(..., description="Attribute name to analyze")
    method: str = Field(
        "quantiles", description="Analysis method (quantiles, equal-interval)"
    )
    sample_size: int = Field(
        10000, ge=100, le=100000, description="Maximum features to sample"
    )


class StatsResponse(BaseModel):
    """Response model for data analysis."""

    attribute: str
    method: str
    sample_size: int
    total_features: int

    # Basic statistics
    min: float
    max: float
    mean: float
    median: float
    std: float
    count: int

    # Data characteristics
    is_numeric: bool
    is_categorical: bool


class VectorInfo(BaseModel):
    """Information about vector dataset."""

    feature_count: int
    geometry_types: List[str]
    attributes: List[str]
    crs: Optional[str]
    statistics: Dict[str, "AttributeStatistics"]


class AttributeStatistics(BaseModel):
    """Basic statistics for a numeric attribute."""

    min: float
    max: float
    mean: float
    p2: float
    p98: float


# Update forward references (if any forward refs remain)
VectorInfo.model_rebuild()
