"""``RegionLoader`` — root derived loader producing the project region.

Per ``docs/architecture/19_POPULATION_VERTICAL_SLICE.md`` "Curated
features": the region is one of the spatial-unit options the
population workflow attaches observations to. RegionLoader reads the
``region`` definition from the project config (passed in
``ctx.params``) and writes a single ``region`` feature to
``curated.feature``.

The loader supports two region definitions: ``kind="bounds"`` (a
bbox tuple, the modern v2 default) and ``kind="file"`` (a polygon
read from disk via geopandas). ``kind="place"`` — geocoding a place
name via Nominatim or similar — is deferred to v1.x or v2.

The loader is decorated as ``provider="derived"`` with empty
``upstream_loaders`` (it consumes project intent, not another
loader's output) — the "root derived" pattern documented on the
``@source_loader`` decorator.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import shapely.geometry  # type: ignore[import-untyped]
import shapely.ops  # type: ignore[import-untyped]
import shapely.wkb  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, model_validator
from shapely.geometry.base import BaseMultipartGeometry  # type: ignore[import-untyped]

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

REGION_SOURCE_RECORD_REF = "project_region"
"""The fixed ``source_record_ref`` stamped on the project region feature.

v1 has exactly one region per project, so this is a module constant rather
than a configurable parameter. Downstream loaders (Grid, RasterGrid, …)
default their ``region_record_ref`` to the same value. If multi-region
projects land later, re-introduce a per-instance parameter then."""


def _coerce_to_polygonal(geom: Any, *, context: str) -> Any:
    """Reduce ``geom`` to its polygonal area, dropping non-areal parts.

    ``shapely``'s ``intersection`` and ``union_all`` can return a
    ``GeometryCollection`` mixing polygons with dangling lines/points —
    e.g. when two polygons touch only along an edge. Only the polygonal
    part is a valid region; the slivers must be dropped before the
    geometry is stored as a ``region`` feature, or downstream raster /
    network steps operate on a degenerate shape.

    Raises ``ValueError`` when nothing polygonal with positive area
    survives — an all-line/point result is a mis-configured polygon
    file or ``where`` filter, not a region. (``is_empty`` alone does
    not catch this: a collection of only lines is non-empty but has
    zero area.)
    """
    polygonal: Any
    if isinstance(geom, shapely.geometry.Polygon | shapely.geometry.MultiPolygon):
        polygonal = geom
    elif isinstance(geom, BaseMultipartGeometry):
        parts = [
            part
            for part in geom.geoms
            if isinstance(
                part, shapely.geometry.Polygon | shapely.geometry.MultiPolygon
            )
        ]
        polygonal = (
            shapely.ops.unary_union(parts) if parts else shapely.geometry.Polygon()
        )
    else:  # LineString, Point, LinearRing, …
        polygonal = shapely.geometry.Polygon()
    if polygonal.is_empty or polygonal.area == 0.0:
        raise ValueError(
            f"RegionLoader: {context} produced no polygonal area (the "
            "result was empty or contained only lines/points). This "
            "usually means a mis-configured polygon file, layer, or "
            "`where` filter — or two polygons that only touch at their "
            "boundary."
        )
    return polygonal


class UrbanClipSpec(BaseModel):
    """Optional urban-region polygon used to clip the base bbox.

    Reproduces legacy v0's ``urban_intersection: true`` YAML flag:
    the study region becomes the **intersection** of the base
    region (bbox) and an urban-centre polygon (typically from the
    GHS Urban Centres Database). For Las Palmas this drops the
    rural periphery and shifts region-level population from the
    full-municipal ~401,346 to the urban ~333,051.

    Three forms supported:

    - ``polygon_path``: file path to a GeoJSON / GeoPackage /
      Shapefile readable by geopandas. Required.
    - ``layer``: optional layer name (only meaningful for
      multi-layer formats like GeoPackage; ignored for single-
      layer formats).
    - ``where``: optional pandas-style query string applied to
      the loaded GeoDataFrame to filter to a single urban centre
      (e.g., ``"UC_NM_MN.str.contains('Las Palmas', na=False)"``
      mirroring legacy YAML's ``urban_query``).

    All surviving rows are unioned into a single (Multi)Polygon,
    reprojected to EPSG:4326 if needed, and intersected with the
    base bbox.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    polygon_path: str
    layer: str | None = None
    where: str | None = None


class RegionFromFileSpec(BaseModel):
    """File-based base region: read a polygon from disk.

    Same shape as ``UrbanClipSpec`` (it's the same operation:
    "read a polygon from a file, optionally pick one row by
    attribute"), separated for clarity in configs and for
    semantic distinction in lineage.

    Three forms supported:

    - ``polygon_path``: file path to a GeoJSON / GeoPackage /
      Shapefile readable by geopandas. Required.
    - ``layer``: optional layer name (multi-layer formats only).
    - ``where``: optional pandas-style query string to filter to a
      single row by attribute (e.g.
      ``"name == 'Las Palmas de Gran Canaria'"``).

    All surviving rows are unioned into a single (Multi)Polygon
    and reprojected to EPSG:4326 if needed.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    polygon_path: str
    layer: str | None = None
    where: str | None = None


class RegionLoaderParams(BaseModel):
    """Validated input for ``RegionLoader``.

    Two alternative ways to define the project region:

    - ``kind="bounds"`` (default): rectangular bbox in ``crs``.
      Modern v2 default. Cheap and config-only.
    - ``kind="file"``: load a polygon from a file (GeoJSON,
      GeoPackage, Shapefile). Required when the actual region
      shape isn't a rectangle (e.g., reproducing a legacy
      municipal-boundary analysis). Reads via geopandas, optional
      filter via pandas .query(), auto-reprojects to EPSG:4326.

    Both alternatives flow into the same downstream pipeline; the
    optional ``urban_clip`` intersects the resulting polygon with
    a GHS UCDB urban-centre polygon for legacy-equivalent
    ``urban_intersection: true`` semantics.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str = "bounds"
    """``"bounds"`` (default) or ``"file"``. Selects which of
    ``bbox`` / ``region_file`` is required. ``"place"`` is
    deferred (needs a geocoder)."""

    bbox: tuple[float, float, float, float] | None = None
    """``(lon_min, lat_min, lon_max, lat_max)`` in ``crs``.
    Required when ``kind="bounds"``."""

    crs: str = "EPSG:4326"
    """v1 stores all geometries as EPSG:4326 (per
    06_CANONICAL_DATA_MODEL.md "CRS invariant"); a non-EPSG:4326
    bbox is rejected at load time. File-based regions are
    auto-reprojected at read time."""

    region_file: RegionFromFileSpec | None = None
    """Required when ``kind="file"``. See ``RegionFromFileSpec``
    for fields. Mutually exclusive with ``bbox`` semantically
    (the validator enforces correct combinations)."""

    feature_type_id: str
    """The pre-registered ``feature_type.id`` for ``region``. The
    loader doesn't manage the feature_type lifecycle (that's
    ``feature_type`` repository territory); it just stamps the id
    on the feature row."""

    urban_clip: UrbanClipSpec | None = None
    """When set, intersect the base region (bbox or file polygon)
    with the urban polygon read from the spec. Reproduces legacy
    v0's ``urban_intersection: true`` YAML flag.

    Default ``None`` means "use the base region as-is" (modern v2
    default). Operators reproducing legacy v0 numbers should set
    this; modern analyses can leave it unset."""

    @model_validator(mode="after")
    def _consistent_kind(self) -> RegionLoaderParams:
        # Pydantic v2 wraps every validator exception as
        # ValidationError, so raising NotImplementedError here would
        # be silently mis-typed by the time it reaches the runner.
        # ValueError is the correct kind for "config we got is wrong"
        # at this layer; the runner re-raises it as
        # LoaderRegistryError uniformly.
        if self.kind not in ("bounds", "file"):
            raise ValueError(
                f"RegionLoader: kind must be 'bounds' or 'file'; got "
                f"{self.kind!r}. (kind='place' needs a geocoder; "
                "deferred to v1.x or v2.)"
            )
        if self.kind == "bounds":
            if self.bbox is None:
                raise ValueError("RegionLoader: kind='bounds' requires bbox to be set.")
            if self.region_file is not None:
                raise ValueError(
                    "RegionLoader: kind='bounds' rejects region_file "
                    "(set kind='file' to use a polygon file instead)."
                )
            if self.crs != "EPSG:4326":
                raise ValueError(
                    f"RegionLoader v1 requires bbox in EPSG:4326; got "
                    f"{self.crs!r}. (File-based regions auto-reproject; "
                    "set kind='file' if the source is in a different CRS.)"
                )
            lon_min, lat_min, lon_max, lat_max = self.bbox
            if not (lon_min < lon_max and lat_min < lat_max):
                raise ValueError(
                    "bbox must be (lon_min, lat_min, lon_max, lat_max) with "
                    "lon_min < lon_max and lat_min < lat_max"
                )
            # crs is pinned to EPSG:4326 above, so the lon/lat ranges
            # are well-defined; a bbox outside them is a config typo
            # that would otherwise fail confusingly deep in the raster
            # or network loaders.
            if not (-180.0 <= lon_min and lon_max <= 180.0):
                raise ValueError(
                    f"RegionLoader: bbox longitudes must be within "
                    f"[-180, 180]; got lon_min={lon_min}, lon_max={lon_max}."
                )
            if not (-90.0 <= lat_min and lat_max <= 90.0):
                raise ValueError(
                    f"RegionLoader: bbox latitudes must be within "
                    f"[-90, 90]; got lat_min={lat_min}, lat_max={lat_max}."
                )
        else:  # kind == "file"
            if self.region_file is None:
                raise ValueError(
                    "RegionLoader: kind='file' requires region_file to be set."
                )
            if self.bbox is not None:
                raise ValueError(
                    "RegionLoader: kind='file' rejects bbox "
                    "(set kind='bounds' to use a bbox instead)."
                )
        return self


class RegionExpectations(ExpectationSet):
    """Validation suite for the region feature. v1 region projects
    have exactly one region feature, so ``expected_min_features=1``
    is a backstop — ``derive`` either returns exactly one feature or
    raises (degenerate bbox, empty file polygon, and empty urban-clip
    intersection are all rejected before this check)."""

    expected_min_features: int = 1


@source_loader(
    provider="derived",
    integration_role="region",
    upstream_loaders=[],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["region"],
    parameters=RegionLoaderParams,
    expectation_set=RegionExpectations,
)
class RegionLoader:
    """Root derived loader; consumes project region intent, writes
    one ``region`` feature."""

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """Content fingerprint extending the ingestion idempotency key.

        ``kind="file"`` and ``urban_clip`` read external polygon files;
        without a byte fingerprint a re-apply after one of those files
        changes at the same path could reuse a stale ``succeeded``
        ingestion_run and silently rewrite the region under the prior
        run's lineage (runner contract, ``loaders/runner.py``). Hash the
        bytes of every external polygon file (region_file first, then
        urban_clip). ``kind="bounds"`` with no ``urban_clip`` reads no
        files — its content lives entirely in params, so return a stable
        hash of the region-defining params instead (never ``None``).
        """
        import hashlib
        import json

        from ghsci.loaders._fingerprint import sha256_files

        def _polygon_path(spec: Any) -> str | None:
            if isinstance(spec, dict):
                return spec.get("polygon_path")
            return getattr(spec, "polygon_path", None)

        file_paths: list[str] = []
        region_path = _polygon_path(params.get("region_file"))
        if region_path:
            file_paths.append(region_path)
        urban_path = _polygon_path(params.get("urban_clip"))
        if urban_path:
            file_paths.append(urban_path)

        if file_paths:
            return sha256_files(
                file_paths, error_prefix="RegionLoader.source_fingerprint"
            )

        # No external file (kind="bounds", no urban_clip): the region is
        # fully determined by params. Hash the region-defining fields so
        # the fingerprint stays stable across re-runs and shifts when the
        # bbox changes.
        material = json.dumps(
            {
                "kind": params.get("kind", "bounds"),
                "bbox": params.get("bbox"),
                "crs": params.get("crs", "EPSG:4326"),
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = RegionLoaderParams.model_validate(ctx.params)

        attrs: dict[str, Any] = {"crs": params.crs, "kind": params.kind}
        if params.kind == "bounds":
            assert params.bbox is not None  # validator guarantees this
            polygon = shapely.geometry.box(*params.bbox)
            attrs["bbox"] = list(params.bbox)
        else:  # kind == "file"
            assert params.region_file is not None  # validator guarantees
            # `_read_polygon_from_file` returns a coerced polygonal
            # geometry and raises loud on an empty / non-areal result.
            polygon = self._read_polygon_from_file(
                params.region_file.polygon_path,
                params.region_file.layer,
                params.region_file.where,
            )
            attrs["region_file_path"] = params.region_file.polygon_path
            if params.region_file.layer is not None:
                attrs["region_file_layer"] = params.region_file.layer
            if params.region_file.where is not None:
                attrs["region_file_where"] = params.region_file.where

        if params.urban_clip is not None:
            urban_polygon = self._read_polygon_from_file(
                params.urban_clip.polygon_path,
                params.urban_clip.layer,
                params.urban_clip.where,
            )
            # `intersection` can return a GeometryCollection mixing
            # polygons with boundary-touch lines/points; keep only the
            # polygonal area, failing loud on an empty / non-areal
            # result (almost always a wrong polygon file or `where`).
            polygon = _coerce_to_polygonal(
                polygon.intersection(urban_polygon),
                context=(
                    f"urban-clip intersection of the base region with "
                    f"{params.urban_clip.polygon_path!r}"
                ),
            )
            attrs["urban_clip_polygon_path"] = params.urban_clip.polygon_path
            if params.urban_clip.layer is not None:
                attrs["urban_clip_layer"] = params.urban_clip.layer
            if params.urban_clip.where is not None:
                attrs["urban_clip_where"] = params.urban_clip.where

        wkb_hex = shapely.wkb.dumps(polygon).hex().upper()

        feature = FeatureWrite(
            feature_type_id=FeatureTypeId(UUID(params.feature_type_id)),
            type_slug="region",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            geometry_wkb_hex=wkb_hex,
            source_record_ref=REGION_SOURCE_RECORD_REF,
            attributes_json=attrs,
            # Reuse the run's start time so feature.valid_from
            # matches the ingestion_run's timestamp (per
            # 06_CANONICAL_DATA_MODEL.md "valid_from").
            valid_from=ctx.started_at,
        )
        return CuratedWriteBatch(features=[feature])

    @staticmethod
    def _read_polygon_from_file(
        polygon_path: str, layer: str | None, where: str | None
    ) -> Any:
        """Read a polygon (or polygons) from a file, apply optional
        layer + where filter, reproject to EPSG:4326, union into a
        single (Multi)Polygon. Used by both ``kind="file"`` and
        ``urban_clip`` — the operation is the same shape.

        Isolated as a static method so unit tests can monkeypatch it
        (and so ``derive`` stays a pure orchestrator of well-named
        steps).
        """
        import geopandas as gpd

        read_kwargs: dict[str, Any] = {}
        if layer is not None:
            read_kwargs["layer"] = layer
        gdf = gpd.read_file(polygon_path, **read_kwargs)
        if where is not None:
            gdf = gdf.query(where)
            if len(gdf) == 0:
                raise ValueError(
                    f"RegionLoader: where filter {where!r} matched zero "
                    f"rows in {polygon_path!r}. Check the filter "
                    "expression — pandas .query() syntax."
                )
        if gdf.crs is None:
            # Defensive: assume EPSG:4326 when the file omits CRS
            # metadata (matches geopandas' historical default but is
            # an explicit choice here).
            gdf = gdf.set_crs("EPSG:4326")
        elif gdf.crs.to_epsg() != 4326:
            gdf = gdf.to_crs("EPSG:4326")
        return _coerce_to_polygonal(
            gdf.geometry.union_all(),
            context=f"polygon file {polygon_path!r}",
        )


__all__ = [
    "RegionExpectations",
    "RegionFromFileSpec",
    "RegionLoader",
    "RegionLoaderParams",
    "UrbanClipSpec",
]
