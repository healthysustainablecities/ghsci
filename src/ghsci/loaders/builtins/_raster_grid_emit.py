"""Grid-neutral columnar emission for :class:`RasterGridLoader`.

Grid construction and value allocation differ between raster-native, regular
metric, and canonical lattices.  Their curated storage contract does not.  This
module owns that contract once so every grid method can use the Arrow bulk-write
path without constructing three Pydantic models per cell.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from ghsci._abort import raise_if_aborted
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarRelationships,
)
from ghsci.loaders.types import LoaderContext, grid_layer
from ghsci.storage.ids import FeatureId, FeatureTypeId

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams


def empty_grid_batch(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    *,
    feature_type_id: FeatureTypeId,
    analysis_region_id: FeatureId,
    details_json: dict[str, Any] | None = None,
) -> ColumnarCuratedBatch:
    """Encode the same empty-grid contract for every grid strategy."""
    return emit_grid_cells_columnar(
        ctx,
        params,
        feature_type_id=feature_type_id,
        analysis_region_id=analysis_region_id,
        record_refs=[],
        geometries_4326=[],
        values=[],
        rows=[],
        cols=[],
        acquisition_overlap_fractions=[],
        analysis_overlap_fractions=[],
        areas_km2=[],
        extra_attributes=[],
        lineage={},
        details_json=details_json,
    )


def emit_grid_cells_columnar(
    ctx: LoaderContext,
    params: RasterGridLoaderParams,
    *,
    feature_type_id: FeatureTypeId,
    analysis_region_id: FeatureId,
    record_refs: Sequence[str],
    geometries_4326: Sequence[Any] | None = None,
    geometry_wkb: Sequence[bytes] | None = None,
    values: Sequence[float | None],
    rows: Sequence[int],
    cols: Sequence[int],
    acquisition_overlap_fractions: Sequence[float],
    analysis_overlap_fractions: Sequence[float],
    areas_km2: Sequence[float],
    extra_attributes: Sequence[dict[str, Any]] | None,
    lineage: dict[str, Any],
    details_json: dict[str, Any] | None = None,
    population_shares: Sequence[float] | None = None,
) -> ColumnarCuratedBatch:
    """Encode homogeneous grid cells as one validated columnar batch.

    Callers retain ownership of geometry construction and value allocation.
    This function owns IDs, WKB, attributes, containment relationships and the layer
    of the cells' values, matching ``emit_cell`` field-for-field and in the same order.
    ``lineage`` is what the strategy says of all the cells at once: it goes in the
    layer's one provenance note.
    Exactly one of ``geometries_4326`` and ``geometry_wkb`` must be supplied.

    ``analysis_overlap_fractions`` are the cells' AREA fractions inside the analysis
    region: they decide membership (a containment edge for any positive fraction)
    and are stamped as ``analysis_region_area_fraction``. ``population_shares`` (see
    ``_grid_allocation.population_shares``) become ``analysis_region_overlap_fraction``,
    the multiplier every population weight uses; a caller whose cells are pixels of
    the raster read passes none, and the area fraction is the share (a resampled run
    is restamped in ``RasterGridLoader.derive_columnar``).
    """
    columns: tuple[Sequence[Any], ...] = (
        record_refs,
        values,
        rows,
        cols,
        acquisition_overlap_fractions,
        analysis_overlap_fractions,
        areas_km2,
        *([] if population_shares is None else [population_shares]),
    )
    n = len(record_refs)
    if any(len(column) != n for column in columns[1:]):
        raise ValueError("grid-cell column lengths must match record_refs")
    if extra_attributes is not None and len(extra_attributes) != n:
        raise ValueError("grid-cell extra-attribute length must match record_refs")
    if (geometries_4326 is None) == (geometry_wkb is None):
        raise ValueError("provide exactly one of geometries_4326 or geometry_wkb")
    if geometries_4326 is not None:
        if len(geometries_4326) != n:
            raise ValueError("grid-cell geometry length must match record_refs")
        encoded = [bytes(value) for value in shapely.to_wkb(geometries_4326, hex=False)]
    else:
        assert geometry_wkb is not None
        if len(geometry_wkb) != n:
            raise ValueError("grid-cell geometry length must match record_refs")
        encoded = [bytes(value) for value in geometry_wkb]

    ids = [feature_id_for(feature_type_id, ctx.source_id, ref) for ref in record_refs]
    attributes: list[dict[str, Any]] = []
    for i in range(n):
        # Every 1024 rows, matching the accessibility kernels' cadence. This
        # loop is per-cell Python over the whole candidate set, so it is the
        # other place a cancelled run would otherwise sit and wait.
        if i % 1024 == 0:
            raise_if_aborted()
        attributes.append(
            {
                "row": int(rows[i]),
                "col": int(cols[i]),
                "acquisition_region_overlap_fraction": float(
                    acquisition_overlap_fractions[i]
                ),
                "analysis_region_overlap_fraction": float(
                    analysis_overlap_fractions[i]
                    if population_shares is None
                    else population_shares[i]
                ),
                "analysis_region_area_fraction": float(analysis_overlap_fractions[i]),
                # "area": cells are pixels of the raster read, so the area fraction
                # is the share; a resampled run is restamped in ``derive_columnar``.
                "population_share_basis": (
                    "area" if population_shares is None else "pixels"
                ),
                "area_km2": float(areas_km2[i]),
                **({} if extra_attributes is None else extra_attributes[i]),
            }
        )

    relationship_children = np.flatnonzero(
        np.asarray(analysis_overlap_fractions, dtype=np.float64) > 0.0
    ).astype(np.int64, copy=False)
    features = ColumnarFeatures(
        ids=ids,
        geometry_wkb=encoded,
        source_record_ref=list(record_refs),
        attributes_json=attributes,
        feature_type_id=feature_type_id,
        type_slug="grid_cell",
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        valid_from=ctx.started_at,
    )
    layer = grid_layer(
        ctx,
        params.attribute_key,
        unit=params.unit,
        lineage={
            "band": params.band,
            "nodata_policy": params.nodata_policy,
            "grid_method": params.grid_method,
            **lineage,
        },
        feature_ids=ids,
        values=values,
    )
    relationships = ColumnarRelationships(
        parent_ids=[analysis_region_id] * len(relationship_children),
        child_idx=relationship_children,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=ctx.ingestion_run_id,
        valid_from=ctx.started_at,
    )
    return ColumnarCuratedBatch(
        features=features,
        relationships=relationships,
        grid_layers=[layer],
        details_json={} if details_json is None else details_json,
    )


__all__ = ["emit_grid_cells_columnar"]
