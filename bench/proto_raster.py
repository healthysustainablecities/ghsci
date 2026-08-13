"""Prototype: vectorized raster-grid emit path.

Same outputs as ``iterate_pixels_vectorized`` (the current production path),
with the per-cell Python work replaced by array operations:

- bulk WKB encoding (``shapely.to_wkb``) instead of per-cell ``wkb_hex``
- geodesic cell area computed ONCE PER RASTER ROW (a north-up regular lattice
  in its own CRS has latitude-invariant cell shape per row → identical
  geodesic area along the row) instead of one pyproj ``Geod`` call per cell
- overlap fraction resolved by bulk prepared predicates
  (``shapely.covers`` / ``shapely.intersects`` array ops); only true boundary
  cells pay a geodesic intersection
- two emit modes:
    * ``pydantic`` — same FeatureWrite/ObservationWrite/RelationshipWrite
      objects as production (parity-comparable, still per-item model cost)
    * ``arrow``    — three pyarrow tables, no per-item objects (the ceiling:
      what storage's bulk_insert_arrow actually wants)

Scope guard: correct for north-up rasters whose CRS is EPSG:4326 (the GHS-POP
3-arcsec product the population presets fetch). Non-4326 rasters would need
the densify+reproject step vectorized too — measured separately before any
production change.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import shapely
import shapely.geometry
import shapely.ops

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._raster_grid_core import (
    _MAX_STRIPE_PIXELS,
    iter_region_stripes,
    resolve_region_window,
)
from ghsci.loaders.builtins._raster_preflight import validate_raster_source
from ghsci.loaders.types import LoaderContext
from ghsci.roi._geometry import geodesic_area_km2
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite


def iterate_pixels_proto(
    ctx: LoaderContext,
    params: Any,
    region_polygon_4326: Any,
    feature_type_id: Any,
    region_id: Any,
    *,
    analysis_region_polygon_4326: Any | None = None,
    analysis_region_id: Any | None = None,
    emit: str = "pydantic",
) -> tuple[list[Any], list[Any], list[Any]] | dict[str, Any]:
    import rasterio

    analysis_polygon = (
        region_polygon_4326
        if analysis_region_polygon_4326 is None
        else analysis_region_polygon_4326
    )
    analysis_id = region_id if analysis_region_id is None else analysis_region_id

    region_prep = shapely.make_valid(analysis_polygon)
    shapely.prepare(region_prep)

    features: list[Any] = []
    observations: list[Any] = []
    relationships: list[Any] = []
    arrow_rows: dict[str, list] = {
        "record_ref": [],
        "wkb_hex": [],
        "value": [],
        "row": [],
        "col": [],
        "acq_frac": [],
        "ana_frac": [],
        "area_km2": [],
    }

    with rasterio.open(params.source_path) as src:
        raster_crs_str = str(src.crs)
        if not src.crs.to_epsg() == 4326:
            raise NotImplementedError("prototype scope: EPSG:4326 rasters (GHS-POP)")
        source_profile = validate_raster_source(
            src, band=params.band, source_path=str(params.source_path)
        )
        window, region_in_raster = resolve_region_window(
            src, params, region_polygon_4326, source_profile=source_profile
        )
        shapely.prepare(region_in_raster)
        window_transform = src.window_transform(window)
        px_x = abs(window_transform.a)
        px_y = abs(window_transform.e)
        col_off = int(window.col_off)

        # Geodesic area of one cell per GLOBAL raster row — latitude-invariant
        # along the row for a north-up 4326 lattice. Computed lazily per stripe.
        row_area_cache: dict[int, float] = {}

        for band_data, stripe, stripe_transform in iter_region_stripes(
            src,
            params,
            window,
            max_stripe_pixels=_MAX_STRIPE_PIXELS,
            source_profile=source_profile,
        ):
            origin_x = stripe_transform.c
            origin_y = stripe_transform.f
            stripe_row_off = int(stripe.row_off)
            s_rows, s_cols = band_data.shape

            raw = band_data.astype("float64", copy=False)
            flat = raw.ravel()
            finite = np.isfinite(flat)

            rr = np.repeat(np.arange(s_rows), s_cols)
            cc = np.tile(np.arange(s_cols), s_rows)
            minx = origin_x + cc * px_x
            maxx = minx + px_x
            maxy = origin_y - rr * px_y
            miny = maxy - px_y
            boxes = shapely.box(minx, miny, maxx, maxy)

            # Pre-gate identical to production: NoData pixels kept only when
            # they intersect the analysis region (4326 == raster CRS here).
            keep = finite | shapely.intersects(region_prep, boxes)
            if not keep.any():
                continue

            # Acquisition gate (production semantics, array ops).
            if params.pixel_inclusion == "centroid":
                cent = shapely.centroid(boxes[keep])
                acq_kept = shapely.contains(region_in_raster, cent).astype("float64")
                keep_idx = np.flatnonzero(keep)
                sub = acq_kept > 0
                keep2 = keep_idx[sub]
                acq = acq_kept[sub]
            else:
                keep_idx = np.flatnonzero(keep)
                kb = boxes[keep_idx]
                covered = shapely.covers(region_in_raster, kb)
                inter_needed = ~covered & shapely.intersects(region_in_raster, kb)
                acq = covered.astype("float64")
                if inter_needed.any():
                    inter = shapely.intersection(kb[inter_needed], region_in_raster)
                    box_area = shapely.area(kb[inter_needed])
                    ia = shapely.area(inter)
                    with np.errstate(invalid="ignore", divide="ignore"):
                        acq[inter_needed] = np.where(box_area > 0, ia / box_area, 0.0)
                sub = acq > 0
                if params.min_intersection_pct is not None:
                    sub &= acq >= params.min_intersection_pct
                keep2 = keep_idx[sub]
                acq = acq[sub]
            if keep2.size == 0:
                continue

            kb = boxes[keep2]

            # Analysis fraction: covered → 1.0; disjoint → 0.0; boundary →
            # geodesic intersection / geodesic cell area (row-cached).
            covered_a = shapely.covers(region_prep, kb)
            intersects_a = shapely.intersects(region_prep, kb)
            ana = covered_a.astype("float64")
            boundary = ~covered_a & intersects_a

            rows_glob = stripe_row_off + rr[keep2]
            cols_glob = col_off + cc[keep2]

            # Row-cached geodesic areas (exact: lon-translation invariant).
            areas = np.empty(keep2.size, dtype="float64")
            for rg in np.unique(rows_glob):
                m = rows_glob == rg
                first = int(np.flatnonzero(m)[0])
                if rg not in row_area_cache:
                    row_area_cache[int(rg)] = geodesic_area_km2(kb[first])
                areas[m] = row_area_cache[int(rg)]

            if boundary.any():
                b_idx = np.flatnonzero(boundary)
                inter_geoms = shapely.intersection(kb[b_idx], region_prep)
                for j, ig in zip(b_idx, inter_geoms, strict=True):
                    frac = geodesic_area_km2(ig) / areas[j]
                    ana[j] = min(1.0, max(0.0, frac))

            # Values under nodata_policy (prototype supports the population
            # presets' "zero"; "missing"/"error" fall back trivially).
            vals = flat[keep2].copy()
            nodata_mask = ~np.isfinite(vals)
            if nodata_mask.any():
                if params.nodata_policy == "zero":
                    inside = ana > 0
                    drop = nodata_mask & ~inside
                    vals = np.where(nodata_mask, 0.0, vals)
                    if drop.any():
                        keep3 = ~drop
                        keep2, kb, acq, ana, areas, vals = (
                            keep2[keep3],
                            kb[keep3],
                            acq[keep3],
                            ana[keep3],
                            areas[keep3],
                            vals[keep3],
                        )
                        rows_glob = rows_glob[keep3]
                        cols_glob = cols_glob[keep3]
                else:
                    raise NotImplementedError(
                        "prototype scope: nodata_policy='zero' (population presets)"
                    )
            if params.round_value:
                vals = np.round(vals)

            wkb_hexes = [
                h.decode() if isinstance(h, bytes) else h
                for h in shapely.to_wkb(kb, hex=True)
            ]

            if emit == "arrow":
                arrow_rows["record_ref"].extend(
                    f"px_{r}_{c}" for r, c in zip(rows_glob, cols_glob, strict=True)
                )
                arrow_rows["wkb_hex"].extend(wkb_hexes)
                arrow_rows["value"].extend(vals.tolist())
                arrow_rows["row"].extend(rows_glob.tolist())
                arrow_rows["col"].extend(cols_glob.tolist())
                arrow_rows["acq_frac"].extend(acq.tolist())
                arrow_rows["ana_frac"].extend(ana.tolist())
                arrow_rows["area_km2"].extend(areas.tolist())
                continue

            for i in range(keep2.size):
                record_ref = f"px_{rows_glob[i]}_{cols_glob[i]}"
                cell_id = feature_id_for(feature_type_id, ctx.source_id, record_ref)
                value = float(vals[i])
                features.append(
                    FeatureWrite(
                        id=cell_id,
                        feature_type_id=feature_type_id,
                        type_slug="grid_cell",
                        source_id=ctx.source_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=wkb_hexes[i],
                        source_record_ref=record_ref,
                        attributes_json={
                            "row": int(rows_glob[i]),
                            "col": int(cols_glob[i]),
                            "acquisition_region_overlap_fraction": float(acq[i]),
                            "analysis_region_overlap_fraction": float(ana[i]),
                            "area_km2": float(areas[i]),
                            params.attribute_key: value,
                        },
                        valid_from=ctx.started_at,
                    )
                )
                observations.append(
                    ObservationWrite(
                        feature_id=cell_id,
                        source_id=ctx.source_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        attribute_key=params.attribute_key,
                        value_type="numeric",
                        value_numeric=value,
                        quality_flag="ok",
                        unit=params.unit,
                        valid_from=ctx.started_at,
                        lineage_json={
                            "band": params.band,
                            "nodata_policy": params.nodata_policy,
                            "row": int(rows_glob[i]),
                            "col": int(cols_glob[i]),
                            "raster_crs": raster_crs_str,
                        },
                    )
                )
                if ana[i] > 0.0:
                    relationships.append(
                        RelationshipWrite(
                            parent_feature_id=analysis_id,
                            child_feature_id=cell_id,
                            relationship_kind="spatial_containment",
                            derived_from_ingestion_run_id=ctx.ingestion_run_id,
                            valid_from=ctx.started_at,
                        )
                    )

    if emit == "arrow":
        return arrow_rows
    return features, observations, relationships
