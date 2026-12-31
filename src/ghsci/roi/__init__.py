"""Reusable Region-of-Interest resolution — define an ROI anywhere.

Turn a small spec (bounds / file / place / WKT / GeoJSON) into a single
EPSG:4326 polygon, decoupled from the rest of GHSCI (imports nothing from
``ghsci.loaders`` / ``storage`` / ``settings`` / ``orchestration``). Geometry
work is loaded lazily so ``import ghsci.roi`` stays cheap for callers that only
need the specs / shared validator.

    from ghsci.roi import resolve_roi, BoundsSpec, PlaceSpec, WKTSpec

    roi = resolve_roi(BoundsSpec(bbox=(-15.5, 28.0, -15.3, 28.2)))
    roi.geometry      # shapely (Multi)Polygon in EPSG:4326
    roi.bounds        # (minx, miny, maxx, maxy)
    roi.geojson       # GeoJSON mapping

    # place names need a geocoder injected (GeocodingService port):
    from ghsci.geocoding.nominatim import NominatimGeocoder
    geo = NominatimGeocoder(endpoint="https://nominatim.openstreetmap.org",
                            user_agent="my-app/1 (+contact)")
    roi = resolve_roi(PlaceSpec(query="Las Palmas, Spain"), geocoder=geo)
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from ghsci.roi._specs import (
    BoundsSpec,
    FileSpec,
    GeoJSONSpec,
    PlaceSpec,
    WKTSpec,
    require_osm_pin_pair,
    require_valid_lonlat_bbox,
)

if TYPE_CHECKING:
    from ghsci.geocoding import GeocodingService

# Union of accepted ROI source specs.
ROISpec = BoundsSpec | FileSpec | PlaceSpec | WKTSpec | GeoJSONSpec


class ROIError(Exception):
    """A Region of Interest could not be resolved."""


class ROI(BaseModel):
    """A resolved Region of Interest: one polygon in EPSG:4326 + provenance.

    ``raw_bytes`` carries the raw geocoder response for ``place`` ROIs (for
    caching / audit), ``None`` otherwise. ``geometry`` is a shapely
    (Multi)Polygon (typed ``Any`` to avoid importing shapely at module load).
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    geometry: Any
    crs: str = "EPSG:4326"
    provenance: dict[str, Any] = {}
    raw_bytes: bytes | None = None

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return self.geometry.bounds  # type: ignore[no-any-return]

    @property
    def geojson(self) -> dict[str, Any]:
        import shapely.geometry

        return shapely.geometry.mapping(self.geometry)


def resolve_roi(
    spec: ROISpec,
    *,
    geocoder: GeocodingService | None = None,
    buffer_m: float | None = None,
) -> ROI:
    """Resolve a ``spec`` into a :class:`ROI` — one EPSG:4326 polygon plus
    provenance.

    ``geocoder`` (a ``GeocodingService``) is **required** for a ``PlaceSpec``
    and ignored otherwise. When ``buffer_m`` is set the resolved polygon is
    buffered by that many metres (in an auto-picked UTM zone) — the standard
    edge-effect-mitigation buffer.
    """
    import shapely
    import shapely.geometry

    from ghsci.roi import _geometry as g

    raw: bytes | None = None
    if isinstance(spec, BoundsSpec):
        # box() is always a Polygon — no coerce_to_polygonal needed.
        geom = g.reproject_to_4326(shapely.geometry.box(*spec.bbox), spec.crs)
        g.validate_lonlat_bounds(geom, context="bounds")
        provenance: dict[str, Any] = {
            "source_kind": "bounds",
            "bbox": list(spec.bbox),
            "output_crs": "EPSG:4326",
        }
    elif isinstance(spec, FileSpec):
        file_result = g.read_polygon_from_file_with_provenance(
            spec.path, spec.layer, spec.where, source_crs=spec.source_crs
        )
        geom = file_result.geometry
        provenance = {
            "source_kind": "file",
            "path": spec.path,
            "layer": spec.layer,
            "where": spec.where,
            "declared_file_crs": file_result.declared_file_crs,
            "source_crs": file_result.source_crs,
            "source_crs_used": file_result.source_crs_used,
            "output_crs": file_result.output_crs,
        }
    elif isinstance(spec, WKTSpec):
        geom = g.geometry_from_wkt(spec.wkt, spec.crs)
        provenance = {"source_kind": "wkt", "output_crs": "EPSG:4326"}
    elif isinstance(spec, GeoJSONSpec):
        geom = g.geometry_from_geojson(spec.geojson)
        provenance = {"source_kind": "geojson", "output_crs": "EPSG:4326"}
    elif isinstance(spec, PlaceSpec):
        if geocoder is None:
            raise ROIError(
                "resolve_roi: a PlaceSpec needs a geocoder; none was provided."
            )
        geo_result = geocoder.geocode(
            spec.query,
            country_code=spec.country_code,
            which_result=spec.which_result,
            osm_type=spec.osm_type,
            osm_id=spec.osm_id,
        )
        geom = g.coerce_to_polygonal(
            shapely.geometry.shape(geo_result.geojson_geometry),
            context=f"geocoded place query {spec.query!r}",
        )
        g.validate_lonlat_bounds(geom, context=f"geocoded place query {spec.query!r}")
        raw = geo_result.raw_bytes
        provenance = {
            "source_kind": "place",
            "query": spec.query,
            "country_code": geo_result.country_code or spec.country_code,
            "display_name": geo_result.display_name,
            "osm_type": geo_result.osm_type,
            "osm_id": geo_result.osm_id,
            # ODbL requires attribution of the OSM source.
            "source": "OpenStreetMap via Nominatim",
            "licence": "ODbL",
            "output_crs": "EPSG:4326",
        }
    else:  # pragma: no cover - exhaustive over ROISpec
        raise ROIError(f"resolve_roi: unsupported spec type {type(spec).__name__}")

    # One valid polygon for every consumer. Every reader above accepts a
    # self-intersecting ring, and its raw area is the signed sum of its lobes (5.4 km2
    # for a bow-tie whose repaired area is 11.6), while the grid's overlap fractions are
    # measured against the repaired polygon: regional density came out about 2x on the
    # grids that do not refuse invalid regions. Repaired once, here, and said so.
    if not geom.is_valid:
        geom = g.coerce_to_polygonal(
            shapely.make_valid(geom), context=f"{provenance['source_kind']} region"
        )
        provenance = {**provenance, "repaired": "make_valid"}

    g.refuse_antimeridian(geom)

    # One line for every CRS: see ``densify_region``.
    geom = g.densify_region(geom)

    if buffer_m:
        geom = g.buffer_polygon(geom, buffer_m)
        provenance = {**provenance, "buffer_m": buffer_m}

    return ROI(geometry=geom, crs="EPSG:4326", provenance=provenance, raw_bytes=raw)


__all__ = [
    "BoundsSpec",
    "FileSpec",
    "GeoJSONSpec",
    "PlaceSpec",
    "ROI",
    "ROIError",
    "ROISpec",
    "WKTSpec",
    "require_osm_pin_pair",
    "require_valid_lonlat_bbox",
    "resolve_roi",
]
