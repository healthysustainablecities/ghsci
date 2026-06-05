"""``GridLoader`` — derived loader that tessellates the region into
``grid_cell`` features and writes containment relationships in one
atomic batch.

**Status — a non-default alternative.** The v1 default population/grid path
is ``RasterGridLoader`` (cells = raster pixels), which the resolver wires into
every apply. ``GridLoader`` (synthetic tessellation, ``integration_role=
"grid_cells"``) is registered and fully tested but is **not** wired into the
default apply chain — it is retained for legacy vector-grid parity and
non-raster grid use, selectable explicitly. See ``orchestration/resolver.py``.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "CuratedWriteBatch with
relationships": grid cells AND their ``spatial_containment``
relationships to the parent region land in a single
``CuratedWriteBatch``. The runner's ``apply_curated_write_batch``
wraps both writes in one outer ``atomic()`` (DuckDB) so a partial
failure mid-batch leaves no stale closure rows pointing at retired
features.

Implementation note — ``FeatureWrite`` carries an optional ``id``
field (slice 4 added it; see the FeatureWrite docstring). GridLoader
pre-allocates UUIDs client-side so each cell's id is known *before*
the batch is constructed, which lets the same batch carry both the
cell and its containment edge to the parent region.

v1 ships **degree-based regular tessellation**: the loader takes a
``cell_size_deg`` parameter and walks the region's bbox in fixed
increments. Sufficient for the population vertical slice (GHS-POP at
100 m ≈ 0.001° at the equator; cells of 0.005°–0.01° are typical for
city-scale apply tests). Metre-based cells in the project's
``metric_crs`` are a slice-5 follow-up — they need the file-IO +
reprojection toolchain that ``RasterGridLoader`` introduces.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid5

import shapely.geometry  # type: ignore[import-untyped]
import shapely.wkb  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite


class GridLoaderParams(BaseModel):
    """Validated input for ``GridLoader``.

    Two tessellation modes:

    - **Degree mode** (``cell_size_deg`` set): tessellate the region
      bbox in WGS84 degrees. Default modern v2 behaviour.
    - **Metric mode** (``cell_size_m`` + ``metric_crs`` set):
      reproject region to ``metric_crs``, tessellate in metric
      square cells (e.g. 100 m × 100 m), reproject cell geometries
      back to EPSG:4326 for storage. Reproduces legacy v0's 100 m
      grid in the city's local metric CRS — required for legacy
      population parity.

    Exactly one of ``cell_size_deg`` / ``cell_size_m`` must be set.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    cell_size_deg: float | None = None
    """Edge length of each square cell in degrees (degree mode).
    Mutually exclusive with ``cell_size_m``."""

    cell_size_m: float | None = None
    """Edge length of each square cell in metres (metric mode).
    Requires ``metric_crs``. Mutually exclusive with
    ``cell_size_deg``. Legacy default: 100 m."""

    metric_crs: str | None = None
    """Metric CRS used for tessellation when ``cell_size_m`` is set
    (e.g. ``"EPSG:5635"`` for Canary Islands LAEA, ``"EPSG:3857"``
    WebMercator for global default, or a local UTM zone). Ignored
    in degree mode. Cells are tessellated in this CRS, then
    reprojected to EPSG:4326 for storage per the canonical-data-
    model CRS invariant."""

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for ``grid_cell``."""

    region_record_ref: str = "project_region"
    """``source_record_ref`` of the upstream region feature to
    tessellate. v1 has one region per project so the default matches
    RegionLoader's stable key."""

    source_record_ref_prefix: str = "cell"
    """Prefix for synthesized ``source_record_ref`` values; cell
    indices are appended (``cell_0_0``, ``cell_0_1``, …). Stable
    across re-applies so current-row uniqueness retires the prior
    cell on geometry change."""

    min_intersection_pct: float | None = None
    """Drop cells whose intersection with the region covers less
    than this fraction (0.0–1.0) of the cell's total area. Default
    ``None`` keeps every cell that touches the region (modern v2
    behaviour). Legacy v0 uses ``0.1`` (10%) to drop boundary-only
    cells from grid-level rollups, matching the SQL filter:
    ``ST_Area(ST_Intersection(cell, region)) / ST_Area(cell) >= 0.1``.

    Independent of tessellation mode (degree or metric); the ratio
    is computed in the tessellation CRS so it's a pure area-fraction
    invariant.

    Every cell's ``attributes_json["area_intersection_pct"]`` carries
    the computed fraction regardless of whether the filter is
    active — downstream consumers can do their own filtering."""

    @model_validator(mode="after")
    def _exactly_one_cell_size(self) -> GridLoaderParams:
        if self.cell_size_deg is None and self.cell_size_m is None:
            raise ValueError(
                "GridLoader: exactly one of cell_size_deg / cell_size_m "
                "must be set (got both None)."
            )
        if self.cell_size_deg is not None and self.cell_size_m is not None:
            raise ValueError(
                f"GridLoader: cell_size_deg ({self.cell_size_deg!r}) and "
                f"cell_size_m ({self.cell_size_m!r}) are mutually exclusive."
            )
        if self.cell_size_deg is not None and self.cell_size_deg <= 0:
            raise ValueError(f"cell_size_deg must be > 0; got {self.cell_size_deg!r}")
        if self.cell_size_m is not None:
            if self.cell_size_m <= 0:
                raise ValueError(f"cell_size_m must be > 0; got {self.cell_size_m!r}")
            if self.metric_crs is None:
                raise ValueError(
                    "GridLoader: cell_size_m requires metric_crs "
                    "(e.g. 'EPSG:5635' for Canary Islands; or 'EPSG:3857')."
                )
        if self.min_intersection_pct is not None and not (
            0.0 <= self.min_intersection_pct <= 1.0
        ):
            raise ValueError(
                "min_intersection_pct must be in [0.0, 1.0]; got "
                f"{self.min_intersection_pct!r}"
            )
        return self


class GridExpectations(ExpectationSet):
    """Validation suite. Reject runs that produce zero cells
    (degenerate region or cell_size_deg too large for the bbox).
    Containment edges are 1-per-cell so checking ``min_relationships``
    is redundant — the cell-count check captures both."""

    expected_min_features: int = 1
    expected_min_relationships: int = 1


@source_loader(
    provider="derived",
    integration_role="grid_cells",
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["grid_cell"],
    produces_relationship_kinds=["spatial_containment"],
    parameters=GridLoaderParams,
    expectation_set=GridExpectations,
)
class GridLoader:
    """Derived loader; consumes the region feature(s) from
    ``upstreams['region']`` and emits grid_cell features +
    containment edges (region → grid_cell) in one batch."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = GridLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        region_result: LoaderRunResult = upstreams["region"]
        region_feature = self._pick_region(region_result, params.region_record_ref)
        region_polygon = shapely.wkb.loads(
            bytes.fromhex(region_feature.geometry_wkb_hex)
        )
        region_id: FeatureId = region_feature.id

        cells: list[FeatureWrite] = []
        relationships: list[RelationshipWrite] = []

        if params.cell_size_m is not None:
            walker = _walk_grid_metric(
                region_polygon, params.cell_size_m, str(params.metric_crs)
            )
        else:
            walker = _walk_grid(region_polygon, float(params.cell_size_deg))  # type: ignore[arg-type]

        for index_x, index_y, cell_polygon, area_intersection_pct in walker:
            # Optional area-intersection threshold (legacy v0 uses 0.1
            # to drop boundary-only cells from grid-level rollups).
            if (
                params.min_intersection_pct is not None
                and area_intersection_pct < params.min_intersection_pct
            ):
                continue
            # Codex M6 review #28: deterministic feature IDs so
            # re-applies of the same config produce the same ids.
            # Pairs with bulk_insert_features's content-equality
            # no-op: same id + same content → no churn → scenarios
            # that reference baseline cells by feature_id stay valid.
            cell_record_ref_for_id = (
                f"{params.source_record_ref_prefix}_{index_x}_{index_y}"
            )
            cell_id = FeatureId(
                uuid5(
                    NAMESPACE_DNS,
                    f"ghsci.feature|{feature_type_id}|"
                    f"{ctx.source_id}|{cell_record_ref_for_id}",
                )
            )
            wkb_hex = shapely.wkb.dumps(cell_polygon).hex().upper()
            cell_record_ref = f"{params.source_record_ref_prefix}_{index_x}_{index_y}"
            cells.append(
                FeatureWrite(
                    id=cell_id,
                    feature_type_id=feature_type_id,
                    type_slug="grid_cell",
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=wkb_hex,
                    source_record_ref=cell_record_ref,
                    attributes_json={
                        "index_x": index_x,
                        "index_y": index_y,
                        # Always recorded — downstream consumers can
                        # filter even when the loader didn't.
                        "area_intersection_pct": area_intersection_pct,
                    },
                    valid_from=ctx.started_at,
                )
            )
            # spatial_containment: parent = coarser feature (region);
            # child = finer feature (grid_cell). Per
            # 06_CANONICAL_DATA_MODEL.md "feature_relationship" rules.
            relationships.append(
                RelationshipWrite(
                    parent_feature_id=region_id,
                    child_feature_id=cell_id,
                    relationship_kind="spatial_containment",
                    derived_from_ingestion_run_id=ctx.ingestion_run_id,
                    valid_from=ctx.started_at,
                )
            )

        return CuratedWriteBatch(features=cells, relationships=relationships)

    def _pick_region(self, region_result: LoaderRunResult, record_ref: str) -> Any:
        """Return the FeatureRow for the named region from the
        upstream's ``applied['features']``. Strict match on
        ``source_record_ref`` — no "single-feature fallback" because
        that would silently pick the wrong region in multi-region
        projects (e.g., upstream emits ``metro_region`` but caller
        defaults to ``project_region``)."""
        feats = region_result.applied.get("features", [])
        for feat in feats:
            if feat.source_record_ref == record_ref:
                return feat
        raise ValueError(
            f"GridLoader: region feature {record_ref!r} not found in "
            f"upstream 'region' loader's results "
            f"(saw {[f.source_record_ref for f in feats]!r}). "
            "Set GridLoaderParams.region_record_ref to match the "
            "upstream region's source_record_ref."
        )


def _walk_grid(
    region_polygon: Any, cell_size_deg: float
) -> Iterator[tuple[int, int, Any, float]]:
    """Yield ``(index_x, index_y, cell_polygon, area_intersection_pct)``
    tuples covering the region's bbox in regular ``cell_size_deg``
    increments. Skips cells whose intersection with the region is
    empty.

    The fourth tuple element is the fraction (0.0–1.0) of the cell's
    area that overlaps the region — computed in the tessellation
    CRS (degrees here). Used for the optional ``min_intersection_pct``
    filter and stored on every emitted cell.

    Uses bbox-walk + per-cell intersection check — forward-compatible
    with non-axis-aligned regions when file-loaded polygons land in
    slice 5.
    """
    min_x, min_y, max_x, max_y = region_polygon.bounds
    index_y = 0
    y = min_y
    while y < max_y:
        index_x = 0
        x = min_x
        while x < max_x:
            cell = shapely.geometry.box(
                x, y, min(x + cell_size_deg, max_x), min(y + cell_size_deg, max_y)
            )
            if cell.intersects(region_polygon):
                inter = cell.intersection(region_polygon)
                pct = inter.area / cell.area if cell.area > 0 else 0.0
                yield index_x, index_y, cell, pct
            index_x += 1
            x += cell_size_deg
        index_y += 1
        y += cell_size_deg


def _walk_grid_metric(
    region_polygon: Any, cell_size_m: float, metric_crs: str
) -> Iterator[tuple[int, int, Any, float]]:
    """Metric-mode tessellation: project the region into ``metric_crs``,
    walk in metric square cells, and reproject each cell back to
    EPSG:4326 (storage CRS per ``06_CANONICAL_DATA_MODEL.md``).

    Cells emitted in 4326 are slightly distorted from squares (the
    inverse-projection artifact) but represent ~``cell_size_m`` ×
    ``cell_size_m`` ground truth in the project's metric CRS —
    matching how legacy v0 builds its grid. Per-cell area in 4326
    is therefore not exactly equal across cells, but per-cell
    metric area IS equal (legacy invariant).

    Skips cells whose 4326 reprojection has empty intersection with
    the source region.
    """
    import pyproj
    import shapely.ops as sops

    to_metric = pyproj.Transformer.from_crs(
        "EPSG:4326", metric_crs, always_xy=True
    ).transform
    to_4326 = pyproj.Transformer.from_crs(
        metric_crs, "EPSG:4326", always_xy=True
    ).transform

    region_in_metric = sops.transform(to_metric, region_polygon)
    min_x, min_y, max_x, max_y = region_in_metric.bounds

    index_y = 0
    y = min_y
    while y < max_y:
        index_x = 0
        x = min_x
        while x < max_x:
            cell_metric = shapely.geometry.box(
                x, y, min(x + cell_size_m, max_x), min(y + cell_size_m, max_y)
            )
            if cell_metric.intersects(region_in_metric):
                inter_metric = cell_metric.intersection(region_in_metric)
                pct = (
                    inter_metric.area / cell_metric.area
                    if cell_metric.area > 0
                    else 0.0
                )
                cell_4326 = sops.transform(to_4326, cell_metric)
                yield index_x, index_y, cell_4326, pct
            index_x += 1
            x += cell_size_m
        index_y += 1
        y += cell_size_m


__all__ = [
    "GridExpectations",
    "GridLoader",
    "GridLoaderParams",
]
