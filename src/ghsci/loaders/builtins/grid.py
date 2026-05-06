"""``GridLoader`` — derived loader that tessellates the region into
``grid_cell`` features and writes containment relationships in one
atomic batch.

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
reprojection toolchain that ``GhsPopLoader`` introduces.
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
    """Validated input for ``GridLoader``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cell_size_deg: float
    """Edge length of each square cell in degrees."""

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

    @model_validator(mode="after")
    def _positive_cell_size(self) -> GridLoaderParams:
        if self.cell_size_deg <= 0:
            raise ValueError(f"cell_size_deg must be > 0; got {self.cell_size_deg!r}")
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

        for index_x, index_y, cell_polygon in _walk_grid(
            region_polygon, params.cell_size_deg
        ):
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
                    attributes_json={"index_x": index_x, "index_y": index_y},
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
) -> Iterator[tuple[int, int, Any]]:
    """Yield ``(index_x, index_y, cell_polygon)`` tuples covering the
    region's bbox in regular ``cell_size_deg`` increments. Skips
    cells whose intersection with the region is empty.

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
                yield index_x, index_y, cell
            index_x += 1
            x += cell_size_deg
        index_y += 1
        y += cell_size_deg


__all__ = [
    "GridExpectations",
    "GridLoader",
    "GridLoaderParams",
]
