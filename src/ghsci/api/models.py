from typing import Dict, List, Literal, Optional

from pydantic import BaseModel


class BoundsResponse(BaseModel):
    west: float
    south: float
    east: float
    north: float


class StatisticsResponse(BaseModel):
    min: float
    max: float
    mean: float
    p2: float
    p98: float


class RasterInfo(BaseModel):
    type: str = "raster"
    width: int
    height: int
    band_count: int
    dtype: str
    statistics: Dict[str, StatisticsResponse] | None = None


class VectorInfo(BaseModel):
    type: str = "vector"
    feature_count: int
    geometry_types: List[str]
    attributes: List[str]
    statistics: Dict[str, StatisticsResponse] | None = None


class DatasetMetadata(BaseModel):
    bounds: BoundsResponse
    crs: str
    crs_wkt: Optional[str] = None
    type: Literal["raster", "vector"]
    raster_info: Optional[RasterInfo] = None
    vector_info: Optional[VectorInfo] = None


"""API models and data structures."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field

from ghsci.settings import settings


class StatusResponse(BaseModel):
    status: Literal["ok", "error"] = "ok"


class SettingsResponse(BaseModel):
    config: dict
    core: Optional[dict] = None
    jsonSchema: Optional[dict] = None
    meta: Optional[dict] = None


# --- Loader Enums and Models ---
class DataType(str, Enum):
    VECTOR = "vector"
    RASTER = "raster"
    NETWORK = "network"
    TABLE = "table"


class LayerSourceType(str, Enum):
    FILE = "file"
    DATABASE = "database"
    API = "api"
    SERVICE = "service"


class LayerSpec(BaseModel):
    name: str
    data_type: DataType
    crs: Optional[str] = None
    columns: Optional[List[str]] = None
    geometry_type: Optional[str] = None
    description: Optional[str] = None
    year: Optional[int] = None
    # Add more fields as needed


class LayerSource(BaseModel):
    source_type: LayerSourceType
    path: Optional[str] = None
    connection: Optional[
        str
    ] = None  # StorageBackend reference (as string for serialization)
    query: Optional[dict] = None
    service_url: Optional[str] = None
    loader_func: Optional[str] = None  # String reference for serialization
    loader_name: Optional[str] = None
    provider: Optional[str] = None
    # Add more fields as needed


class ParameterSchema(BaseModel):
    """JSON Schema for a parameter field"""

    type: str
    title: Optional[str] = None
    description: Optional[str] = None
    format: Optional[str] = None
    enum: Optional[List[Any]] = None
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    pattern: Optional[str] = None
    items: Optional[Dict[str, Any]] = None
    minItems: Optional[int] = None
    maxItems: Optional[int] = None
    required: Optional[bool] = False
    default: Optional[Any] = None


class IndicatorSchema(BaseModel):
    id: str
    name: str
    description: str
    input_layers: Dict[str, LayerSpec]
    parameters: Dict[str, ParameterSchema]  # Changed from Dict[str, Any] to structured
    output_type: DataType
    output_format: str
    version: str = settings.core.indicator_version


# --- Indicator API Models ---
class IndicatorBasic(BaseModel):
    id: str
    name: str
    description: str
    units: str
    version: str
    category: Optional[str] = None


class RunIndicatorRequest(BaseModel):
    parameters: Dict[str, Any]
    layers: Dict[str, LayerSource]
    # Optional processing CRS (e.g., 'EPSG:32632')
    processing_crs: Optional[str] = None
    # Optional crop boundary provided by client/UI
    # One of: geometry (GeoJSON), or bounds+crs, or place
    boundary: Optional[Dict[str, Any]] = None
    # Optional crop mode: auto (vector exact, raster bbox), bbox, or exact
    crop_mode: Optional[str] = None


class RunIndicatorResponse(BaseModel):
    jobId: str
    indicator_id: str  # Add indicator_id so frontend can immediately display indicator name
    status: Optional[str] = None
    message: Optional[str] = None


class JobResponse(BaseModel):
    id: str  # UUID
    indicator_id: str  # ID of the indicator being computed
    param_hash: str  # Hash of indicator_id + parameters + layers
    status: str
    project_id: Optional[str] = None  # UUID of project (foreign key)
    createdAt: datetime
    startedAt: Optional[datetime] = None
    finishedAt: Optional[datetime] = None
    error: Optional[str] = None
    outputs: Dict[str, Any]
    progress: Optional[float] = None
    modifiedAt: datetime


class ResultItem(BaseModel):
    """Result item information."""

    job_id: str
    name: str
    path: str
    ext: str
    type: str  # This will be the file extension/format type
    metadata: Dict[str, Any]
    sizeBytes: Optional[int] = None
    modifiedAt: Optional[datetime] = None


# Project API models
class ProjectRegion(BaseModel):
    """Region configuration for projects."""

    bounds: List[float]  # [minx, miny, maxx, maxy]
    crs: str  # e.g., 'EPSG:4326'
    name: str


class ProjectResponse(BaseModel):
    """Response model for project data."""

    id: str
    name: str
    description: str
    region: ProjectRegion
    indicators: List[str]
    tags: List[str]
    metadata: Dict[str, Any]
    parameters: Dict[str, Any]
    createdAt: datetime


class ProjectCreateRequest(BaseModel):
    """Request model for creating a new project."""

    name: str
    description: str
    region: ProjectRegion
    indicators: List[str]
    tags: Optional[List[str]] = None
    metadata: Optional[Dict[str, Any]] = None
    parameters: Optional[Dict[str, Any]] = None
    initialSettings: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Optional full settings payload to write as the initial config.yaml. "
            "If provided, it will be written instead of a templated file."
        ),
    )
    # Filesystem side-effects
    createDirectories: bool = Field(
        default=True,
        description="Create projects/<name>/{data/osm,population,output} on create.",
    )
    writeConfigTemplate: bool = Field(
        default=False,
        description="Write a templated config.yaml under the project directory.",
    )


class FilesystemProject(BaseModel):
    id: str  # Project UUID
    name: str
    configPath: str


class ProjectUpdateRequest(BaseModel):
    """Request model for updating an existing project."""

    description: Optional[str] = None
    region: Optional[ProjectRegion] = None
    indicators: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    metadata: Optional[Dict[str, Any]] = None
    parameters: Optional[Dict[str, Any]] = None


class JobLog(BaseModel):
    id: str
    job_id: str
    log_path: str
    created_at: datetime


class JobUpdateRequest(BaseModel):
    status: Optional[str] = None
    progress: Optional[float] = None
    error: Optional[str] = None
    outputs: Optional[Dict[str, Any]] = None
    startedAt: Optional[datetime] = None
    finishedAt: Optional[datetime] = None
    modifiedAt: Optional[datetime] = None


class JobEvent(BaseModel):
    type: Literal["status", "progress", "log", "error", "complete"]
    job_id: str
    indicator: Optional[str] = None
    data: dict


class SimpleResponse(BaseModel):
    message: str


class ApiRootResponse(BaseModel):
    message: str = Field(
        ...,
        json_schema_extra={"example": "GHSCI API is running"},
    )


class ErrorResponse(BaseModel):
    detail: str
    code: Optional[str] = None
