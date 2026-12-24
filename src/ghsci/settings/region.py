"""Region definition (analytical scope) — tagged union over ``kind``."""

from __future__ import annotations

from pathlib import PurePath
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from ghsci.roi import require_osm_pin_pair, require_valid_lonlat_bbox
from ghsci.roi._geometry import LEGACY_STUDY_BUFFER_M
from ghsci.settings._base import CRSCode, SettingsModel

_GEOJSON_REGION_TYPES = frozenset(
    {"Polygon", "MultiPolygon", "Feature", "FeatureCollection", "GeometryCollection"}
)


class _RegionBase(SettingsModel):
    buffer_m: float = Field(default=LEGACY_STUDY_BUFFER_M, ge=0.0)
    """Edge-effect-mitigation buffer for **data acquisition**, in metres
    (default ``1600`` — the legacy GHSCI ``study_buffer``; ``0`` disables). When
    ``> 0``, network / POIs / open-space / sample-points are acquired against the
    region buffered by this distance so boundary-adjacent data isn't truncated,
    while the population grid, indicators, area and reporting stay on the
    unbuffered analysis region. Common to every region ``kind``."""


class RegionFromFile(_RegionBase):
    kind: Literal["file"] = "file"
    path: str
    """Server-side locator of the region file: an absolute path, or a
    ``package://ghsci.loaders.data/<name>`` locator for a bundled example asset
    (resolved at the apply/read boundary — see ``ghsci.bundled_data``). Typed
    ``str``, not ``Path``: pathlib would mangle the ``//`` in a locator, and a
    locator must round-trip the config snapshot byte-identical so the example's
    fingerprint stays stable across deploys."""
    layer: str | None = None
    where: str | None = None
    source_crs: CRSCode | None = None
    """CRS used only when the file carries no embedded CRS metadata. Embedded
    file metadata wins; the project-level default_source_crs fills this when
    omitted."""
    original_filename: str | None = None
    """Provenance/UI only: the human filename the user uploaded (``path`` is an
    opaque server path). Recorded in the snapshot so lineage shows which file
    backs the region, and re-shown by the web editor after a tab switch. The
    resolver excludes it from the RegionLoader file spec — it never influences
    geometry resolution."""
    size_bytes: int | None = None
    """Provenance/UI only: the uploaded file's size in bytes. Same exclusion
    as ``original_filename`` — display/lineage, not a loader input."""
    # Legacy GHSCI's ``urban_intersection: true`` makes the region the boundary
    # INTERSECTED with the urban centre (``_01``). There is no clip step here: supply
    # the intersected polygon. Pointing ``path`` at the urban-centre polygon alone
    # (e.g. GHS-UCDB, with a ``where`` filter) gives the urban centre, which is that
    # region only where the urban centre lies inside the boundary.

    @field_validator("path", mode="before")
    @classmethod
    def _coerce_path(cls, value: Any) -> Any:
        # Pre-locator callers (tests, factories) pass pathlib objects; pydantic
        # v2 does not lax-coerce them into ``str``.
        return str(value) if isinstance(value, PurePath) else value

    @field_validator("source_crs", mode="before")
    @classmethod
    def _blank_source_crs_is_unset(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value


class RegionFromPlace(_RegionBase):
    kind: Literal["place"] = "place"
    query: str
    # Optional disambiguators for the geocoder. ``country_code`` (ISO 3166-1
    # alpha-2) biases the search; ``which_result`` (1-based, matching the
    # osmnx convention) picks among ranked matches. ``osm_type`` + ``osm_id``
    # PIN an exact OSM boundary so re-resolution is reproducible regardless of
    # ranking drift — the values to use are logged on the first resolve.
    country_code: str | None = None
    which_result: int | None = None
    osm_type: Literal["node", "way", "relation"] | None = None
    osm_id: int | None = None

    @model_validator(mode="after")
    def _osm_pin_complete(self) -> RegionFromPlace:
        # Single source of truth for the osm-pin rule (also used by
        # ghsci.roi.PlaceSpec) — no duplicated check.
        require_osm_pin_pair(self.osm_type, self.osm_id)
        return self


class RegionFromWKT(_RegionBase):
    kind: Literal["wkt"] = "wkt"
    wkt: str
    crs: CRSCode = "EPSG:4326"

    @field_validator("wkt")
    @classmethod
    def _non_empty_wkt(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("region WKT must be non-empty")
        return value


class RegionFromGeoJSON(_RegionBase):
    kind: Literal["geojson"] = "geojson"
    geojson: dict[str, Any]
    # GeoJSON is interpreted as EPSG:4326 per RFC 7946.

    @field_validator("geojson")
    @classmethod
    def _valid_geojson_type(cls, value: dict[str, Any]) -> dict[str, Any]:
        geo_type = value.get("type")
        if not isinstance(geo_type, str) or geo_type not in _GEOJSON_REGION_TYPES:
            raise ValueError(
                f"region geojson 'type' must be one of {sorted(_GEOJSON_REGION_TYPES)}"
            )
        return value


class RegionFromBounds(_RegionBase):
    kind: Literal["bounds"] = "bounds"
    bbox: tuple[float, float, float, float]
    # A bounds region is always interpreted in EPSG:4326 (the v1 geometry
    # invariant): RegionLoader rejects a non-4326 bbox and the resolver never
    # forwards a CRS for bounds. For a region in another CRS use ``kind="file"``
    # (auto-reprojected). No ``crs`` knob here, so the user-facing model can't
    # promise something the loader silently ignores.

    @model_validator(mode="after")
    def _bbox_valid(self) -> RegionFromBounds:
        # Single source of truth for the bbox-validity rule (also used by
        # RegionLoaderParams) — no duplicated check.
        require_valid_lonlat_bbox(self.bbox)
        return self


RegionDefinition = Annotated[
    RegionFromFile
    | RegionFromPlace
    | RegionFromWKT
    | RegionFromGeoJSON
    | RegionFromBounds,
    Field(discriminator="kind"),
]
