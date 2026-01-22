from typing import Annotated, Dict, List, Literal, Optional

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

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import ghsci.settings as settings_mod


class StatusResponse(BaseModel):
    status: Literal["ok", "error"] = "ok"


class SettingsResponse(BaseModel):
    config: dict
    # core: Optional[dict] = None
    # jsonSchema: Optional[dict] = None
    # meta: Optional[dict] = None


# --- Loader Enums and Models ---
class DataType(str, Enum):
    VECTOR = "vector"
    RASTER = "raster"
    NETWORK = "network"
    TABLE = "table"


class LayerSourceType(str, Enum):
    FILE = "file"
    DATABASE = "database"
    SERVICE = "service"


class LayerSpec(BaseModel):
    model_config = ConfigDict(json_serialize_exclude_none=True)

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
    loader_func: Optional[str] = None
    # Add more fields as needed


class ParameterSchema(BaseModel):
    """JSON Schema for a parameter field"""

    model_config = ConfigDict(json_serialize_exclude_none=True)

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
    """Unified indicator schema model.

    Detailed fields (input_layers, parameters, output_type, output_format) are optional
    for list endpoints. Use response_model_exclude_none=True to omit None values.
    """

    id: str
    name: str
    description: str
    version: str = Field(
        default_factory=lambda: settings_mod.get_settings().core.indicator_version
    )

    # Detailed fields (optional for list endpoints)
    input_layers: Optional[Dict[str, LayerSpec]] = None
    parameters: Optional[Dict[str, ParameterSchema]] = None
    output_type: Optional[DataType] = None
    output_format: Optional[str] = None

    # Additional metadata (from IndicatorBasic)
    units: Optional[str] = None
    category: Optional[str] = None
    tags: Optional[List[str]] = None
    # Prerequisites remain as IDs; enriched schemas exposed separately
    prerequisites: Optional[List[str]] = None
    # Optional enriched prerequisite schemas (response-only)
    prerequisite_schemas: Optional[List["IndicatorSchema"]] = None


class RunIndicatorRequest(BaseModel):
    parameters: Dict[str, Any]
    layers: Dict[str, LayerSource]
    # Optional processing CRS (e.g., 'EPSG:32632')
    processing_crs: Optional[str] = None
    # Control deduplication behavior
    allow_duplicate: bool = Field(
        default=True,
        description="If True, creates new job even if identical parameters exist",
    )
    # Optional per-prerequisite specs (explicit inputs for prerequisite indicators)
    prerequisites: Optional[Dict[str, "RunIndicatorRequest"]] = None
    # Optional sample_points configuration (overrides config.yaml if provided)
    sample_points: Optional[Dict[str, Any]] = None


# Rebuild forward references
RunIndicatorRequest.model_rebuild()
IndicatorSchema.model_rebuild()


class RunIndicatorResponse(BaseModel):
    run_id: str
    target_job_id: str
    jobs: Dict[str, str]
    indicator_id: (
        str  # Add indicator_id so frontend can immediately display indicator name
    )
    status: Optional[str] = None
    message: Optional[str] = None


class OutputArtifact(BaseModel):
    """Explicit job output artifact (industry-standard representation).

    Separates semantic kind (DataType) from serialization format and file extension.
    """

    kind: DataType
    format: str
    ext: str
    path: str
    mime: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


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
    outputs: List[OutputArtifact]
    progress: Optional[float] = None
    context: Optional[
        Dict[str, Any]
    ] = None  # Region/CRS snapshot captured at submission
    # modifiedAt removed - use createdAt, startedAt, finishedAt for tracking


class ResultItem(BaseModel):
    """Result item information."""

    job_id: str
    indicator_id: str
    path: str
    ext: str
    type: str  # This will be the file extension/format type
    layer_type: str  # "vector" or "raster"
    metadata: Dict[str, Any]
    sizeBytes: Optional[int] = None
    modifiedAt: Optional[datetime] = None


# Project API models
class ProjectRegion(BaseModel):
    """Region configuration for projects."""

    bounds: List[float] = Field(
        ...,
        description="[minx, miny, maxx, maxy] bounding box expressed in the given CRS",
        min_length=4,
        max_length=4,
    )
    # Optional GeoJSON geometry (Polygon/MultiPolygon) in the declared CRS
    geometry: Optional[dict] = Field(
        default=None,
        description="Optional GeoJSON Polygon/MultiPolygon for the region, expressed in the declared CRS",
    )
    crs: str = Field(
        ...,
        description="Coordinate reference system identifier (e.g., 'EPSG:4326')",
        min_length=1,
        max_length=64,
    )
    name: str = Field(
        ...,
        description="Human readable region name",
        min_length=1,
        max_length=255,
    )

    @field_validator("bounds")
    @classmethod
    def validate_bounds(cls, value: List[float]) -> List[float]:
        if len(value) != 4:
            raise ValueError(
                "Region bounds must contain exactly four values: [minx, miny, maxx, maxy]."
            )

        minx, miny, maxx, maxy = value
        for component in value:
            if not isinstance(component, (float, int)):
                raise ValueError("Region bounds must be numeric values.")

        if minx >= maxx:
            raise ValueError("Region bounds invalid: minx must be less than maxx.")
        if miny >= maxy:
            raise ValueError("Region bounds invalid: miny must be less than maxy.")
        return [float(component) for component in value]

    @field_validator("crs")
    @classmethod
    def validate_crs(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Region CRS cannot be empty.")
        if not re.fullmatch(r"[A-Za-z0-9:_.\-/]+", cleaned):
            raise ValueError("Region CRS contains invalid characters.")
        return cleaned

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Region name cannot be empty.")
        return cleaned


class BaseProjectRegionInput(BaseModel):
    """Base class for project region input."""

    name: str = Field(default="", min_length=1, max_length=255)
    crs: str = Field(default="EPSG:4326", min_length=1, max_length=64)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Region name cannot be empty.")
        return cleaned

    @field_validator("crs")
    @classmethod
    def _validate_crs(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Region CRS cannot be empty.")
        if not re.fullmatch(r"[A-Za-z0-9:_.\-/]+", cleaned):
            raise ValueError("Region CRS contains invalid characters.")
        return cleaned


class BoundsProjectRegionInput(BaseProjectRegionInput):
    """Region defined by bounding box."""

    type: Literal["bounds"] = "bounds"
    bounds: List[float] = Field(..., min_length=4, max_length=4)

    @field_validator("bounds")
    @classmethod
    def _validate_bounds(cls, value: List[float]) -> List[float]:
        if len(value) != 4:
            raise ValueError(
                "Region bounds must contain exactly four values: [minx, miny, maxx, maxy]."
            )
        minx, miny, maxx, maxy = value
        for component in value:
            if not isinstance(component, (float, int)):
                raise ValueError("Region bounds must be numeric values.")
        if minx >= maxx:
            raise ValueError("Region bounds invalid: minx must be less than maxx.")
        if miny >= maxy:
            raise ValueError("Region bounds invalid: miny must be less than maxy.")
        return [float(component) for component in value]


class FileProjectRegionInput(BaseProjectRegionInput):
    """Region defined by a polygon file."""

    type: Literal["file"] = "file"
    file: str = Field(..., min_length=1)


class PlaceProjectRegionInput(BaseProjectRegionInput):
    """Region defined by a place name."""

    type: Literal["place"] = "place"
    place: str = Field(..., min_length=1)


ProjectRegionInput = Annotated[
    Union[BoundsProjectRegionInput, FileProjectRegionInput, PlaceProjectRegionInput],
    Field(discriminator="type"),
]


def region_input_to_project_region(region_input: ProjectRegionInput) -> ProjectRegion:
    """Convert discriminated union region input to ProjectRegion for API responses.

    For bounds type: use bounds directly
    For place/file types: use placeholder bounds (actual geometry resolved later)
    """
    if isinstance(region_input, BoundsProjectRegionInput):
        return ProjectRegion(
            name=region_input.name,
            crs=region_input.crs,
            bounds=region_input.bounds,
            geometry=None,
        )
    else:
        # For place/file types, use placeholder bounds
        # Real geometry will be resolved when the project is actually used
        return ProjectRegion(
            name=region_input.name,
            crs=region_input.crs,
            bounds=[0.0, 0.0, 1.0, 1.0],  # Placeholder
            geometry=None,
        )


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


PROJECT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")
RESERVED_PROJECT_NAMES = {
    "api",
    "static",
    "docs",
    "active",
    "fs",
    "admin",
}


class ProjectCreateRequest(BaseModel):
    """Request model for creating a new project."""

    name: str = Field(
        ...,
        description="Unique project name (alphanumeric, dash, underscore, dot)",
        min_length=1,
        max_length=255,
    )
    description: str = Field(
        ...,
        description="Project description",
        min_length=1,
        max_length=1000,
    )
    indicators: List[str] = Field(
        default_factory=list,
        description="Identifiers for indicators initially linked to the project",
    )
    tags: Optional[List[str]] = Field(
        default=None,
        description="Optional tags describing the project",
    )
    metadata: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional metadata payload",
    )
    parameters: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional parameter overrides",
    )
    config: Dict[str, Any] = Field(
        ...,
        description="Full configuration payload containing region, osm, population, etc. (matches config.yaml structure)",
    )

    @field_validator("name")
    @classmethod
    def validate_project_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Project name cannot be empty.")
        if len(cleaned) > 255:
            raise ValueError(
                "Project name exceeds the maximum length of 255 characters."
            )
        if not PROJECT_NAME_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "Project name must contain only letters, numbers, hyphen, underscore, or dot."
            )
        if ".." in cleaned:
            raise ValueError("Project name cannot contain consecutive dots.")
        if cleaned.startswith(".") or cleaned.endswith("."):
            raise ValueError("Project name cannot start or end with a dot.")
        if cleaned.lower() in RESERVED_PROJECT_NAMES:
            raise ValueError(f"Project name '{cleaned}' is reserved.")
        return cleaned

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Project description cannot be empty.")
        return cleaned


class ProjectCreateInput(BaseModel):
    """Input model for creating a new project with full configuration.

    This model is used at the API boundary; it contains all configuration including region.
    """

    name: str = Field(
        ...,
        description="Unique project name (alphanumeric, dash, underscore, dot)",
        min_length=1,
        max_length=255,
    )
    description: str = Field(
        ..., description="Project description", min_length=1, max_length=1000
    )
    indicators: List[str] = Field(
        default_factory=list, description="Initial indicator identifiers"
    )
    tags: Optional[List[str]] = None
    metadata: Optional[Dict[str, Any]] = None
    parameters: Optional[Dict[str, Any]] = None
    config: Dict[str, Any] = Field(
        ...,
        description="Full configuration payload containing region, osm, population, etc. (matches config.yaml structure)",
    )

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Project name cannot be empty.")
        if len(cleaned) > 255:
            raise ValueError(
                "Project name exceeds the maximum length of 255 characters."
            )
        if not PROJECT_NAME_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "Project name must contain only letters, numbers, hyphen, underscore, or dot."
            )
        if ".." in cleaned:
            raise ValueError("Project name cannot contain consecutive dots.")
        if cleaned.startswith(".") or cleaned.endswith("."):
            raise ValueError("Project name cannot start or end with a dot.")
        if cleaned.lower() in RESERVED_PROJECT_NAMES:
            raise ValueError(f"Project name '{cleaned}' is reserved.")
        return cleaned

    @field_validator("description")
    @classmethod
    def _validate_desc(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Project description cannot be empty.")
        return cleaned


class FilesystemProject(BaseModel):
    id: str
    name: str
    config: str


class ProjectSummary(BaseModel):
    id: str
    name: str
    description: str
    createdAt: datetime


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


class JobUpdateEvent(BaseModel):
    job_id: str
    indicator_id: Optional[str] = None
    status: Optional[str] = None
    step: Optional[str] = None
    message: str = ""
    progress: Optional[float] = None
    error: Optional[str] = None
    outputs: Optional[Dict[str, Any]] = None
    project_id: Optional[str] = None
    startedAt: Optional[datetime] = None
    finishedAt: Optional[datetime] = None
    timestamp: datetime


class SimpleResponse(BaseModel):
    message: str


class ApiRootResponse(BaseModel):
    message: str = Field(
        ...,
        json_schema_extra={"example": "GHSCI API is running"},
    )


class ErrorResponse(BaseModel):
    """Simplified error response following modern API best practices."""

    code: str = Field(..., description="Machine-readable error code")
    message: str = Field(..., description="Human-readable error message")
    errors: Optional[List[Dict[str, str]]] = Field(
        None, description="Field-specific validation errors"
    )


# Centralized HTTP status code to error code mapping
HTTP_STATUS_TO_ERROR_CODE = {
    400: "BAD_REQUEST",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    500: "INTERNAL_ERROR",
    503: "SERVICE_UNAVAILABLE",
}
