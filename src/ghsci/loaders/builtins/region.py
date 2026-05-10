"""``RegionLoader`` — root derived loader producing the project region.

Per ``docs/architecture/19_POPULATION_VERTICAL_SLICE.md`` "Curated
features": the region is one of the spatial-unit options the
population workflow attaches observations to. RegionLoader reads the
``region`` definition from the project config (passed in
``ctx.params``) and writes a single ``region`` feature to
``curated.feature``.

v1 supports ``RegionFromBounds`` only (a bbox tuple). The other two
``RegionDefinition`` variants are deferred:

- ``RegionFromFile`` — needs ``pyogrio`` to read GeoJSON / Shapefile
  / GeoPackage layers; lands when M5 slice 5 introduces the file-IO
  toolchain for ``GhsPopLoader``.
- ``RegionFromPlace`` — needs an external geocoder (Nominatim or
  similar); v1.x or v2.

The loader is decorated as ``provider="derived"`` with empty
``upstream_loaders`` (it consumes project intent, not another
loader's output) — the "root derived" pattern documented on the
``@source_loader`` decorator.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import shapely.geometry  # type: ignore[import-untyped]
import shapely.wkb  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite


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


class RegionLoaderParams(BaseModel):
    """Validated input for ``RegionLoader``.

    Mirrors ``ghsci.settings.region.RegionFromBounds`` for v1; future
    versions add ``kind="file"`` / ``kind="place"`` discrimination.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str = "bounds"
    """v1 only accepts ``bounds``; ``file`` and ``place`` raise
    ``NotImplementedError`` until their loaders ship."""

    bbox: tuple[float, float, float, float]
    """``(lon_min, lat_min, lon_max, lat_max)`` in ``crs``."""

    crs: str = "EPSG:4326"
    """v1 stores all geometries as EPSG:4326 (per
    06_CANONICAL_DATA_MODEL.md "CRS invariant"); a non-EPSG:4326
    bbox is rejected at load time. Future work projects on the way in."""

    feature_type_id: str
    """The pre-registered ``feature_type.id`` for ``region``. The
    loader doesn't manage the feature_type lifecycle (that's
    ``feature_type`` repository territory); it just stamps the id
    on the feature row."""

    source_record_ref: str = "project_region"
    """Stable upstream key. v1 always uses ``project_region`` since
    a project has one region; if multi-region projects land later,
    this becomes a per-region slug."""

    urban_clip: UrbanClipSpec | None = None
    """When set, intersect the base bbox with the urban polygon read
    from the spec. Reproduces legacy v0's ``urban_intersection: true``
    YAML flag — required for Las Palmas-style legacy parity (otherwise
    the region includes ~20% rural area not in the legacy reference).

    Default ``None`` means "use the bbox as-is" (modern v2 default).
    Operators reproducing legacy v0 numbers should set this; modern
    analyses can leave it unset."""

    @model_validator(mode="after")
    def _supported_kind(self) -> RegionLoaderParams:
        # Pydantic v2 wraps every validator exception as
        # ValidationError, so raising NotImplementedError here would
        # be silently mis-typed by the time it reaches the runner.
        # ValueError is the correct kind for "config we got is wrong"
        # at this layer; the runner re-raises it as
        # LoaderRegistryError uniformly.
        if self.kind != "bounds":
            raise ValueError(
                f"RegionLoader v1 only supports kind='bounds'; got {self.kind!r}. "
                "kind='file' lands when GhsPopLoader's file-IO toolchain "
                "is wired (M5 slice 5); kind='place' needs a geocoder "
                "(deferred to v1.x or v2)."
            )
        if self.crs != "EPSG:4326":
            raise ValueError(
                f"RegionLoader v1 requires bbox in EPSG:4326; got {self.crs!r}. "
                "Reprojection-on-ingest lands with the file-IO toolchain "
                "(M5 slice 5)."
            )
        lon_min, lat_min, lon_max, lat_max = self.bbox
        if not (lon_min < lon_max and lat_min < lat_max):
            raise ValueError(
                "bbox must be (lon_min, lat_min, lon_max, lat_max) with "
                "lon_min < lon_max and lat_min < lat_max"
            )
        return self


class RegionExpectations(ExpectationSet):
    """Validation suite for the region feature. v1 region projects
    have exactly one region feature; ``expected_min_features=1``
    rejects the run if the loader produces zero (e.g. degenerate
    bbox)."""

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

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = RegionLoaderParams.model_validate(ctx.params)

        polygon = shapely.geometry.box(*params.bbox)
        attrs: dict[str, Any] = {
            "bbox": list(params.bbox),
            "crs": params.crs,
        }
        if params.urban_clip is not None:
            polygon = self._intersect_with_urban_clip(polygon, params.urban_clip)
            if polygon.is_empty:
                # Fail loud — empty intersection is almost always a
                # mis-configured `where` filter or wrong polygon file.
                raise ValueError(
                    "RegionLoader: urban-clip intersection is empty. "
                    f"Check that {params.urban_clip.polygon_path!r} actually "
                    f"intersects the base bbox {params.bbox} (and that any "
                    f"`where` filter {params.urban_clip.where!r} is correct)."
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
            source_record_ref=params.source_record_ref,
            attributes_json=attrs,
            # Reuse the run's start time so feature.valid_from
            # matches the ingestion_run's timestamp (per
            # 06_CANONICAL_DATA_MODEL.md "valid_from").
            valid_from=ctx.started_at,
        )
        return CuratedWriteBatch(features=[feature])

    @staticmethod
    def _intersect_with_urban_clip(base_polygon: Any, spec: UrbanClipSpec) -> Any:
        """Read the urban polygon, apply optional layer + where
        filter, reproject to EPSG:4326, union, intersect with the
        base polygon. Isolated as a static method so unit tests
        can monkeypatch it (and so `derive` stays a pure orchestrator
        of well-named steps)."""
        import geopandas as gpd

        read_kwargs: dict[str, Any] = {}
        if spec.layer is not None:
            read_kwargs["layer"] = spec.layer
        gdf = gpd.read_file(spec.polygon_path, **read_kwargs)
        if spec.where is not None:
            gdf = gdf.query(spec.where)
            if len(gdf) == 0:
                raise ValueError(
                    f"RegionLoader: urban_clip.where {spec.where!r} matched "
                    f"zero rows in {spec.polygon_path!r}. Check the filter "
                    "expression — pandas .query() syntax."
                )
        if gdf.crs is None:
            # Defensive: assume EPSG:4326 when the file omits CRS
            # metadata (matches geopandas' historical default but is
            # an explicit choice here).
            gdf = gdf.set_crs("EPSG:4326")
        elif gdf.crs.to_epsg() != 4326:
            gdf = gdf.to_crs("EPSG:4326")
        urban_polygon = gdf.geometry.union_all()
        return base_polygon.intersection(urban_polygon)


__all__ = [
    "RegionExpectations",
    "RegionLoader",
    "RegionLoaderParams",
    "UrbanClipSpec",
]
