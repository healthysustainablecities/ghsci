from __future__ import annotations

from typing import Dict

import geopandas as gpd
import numpy as np


def aggregate(
    results: Dict[str, gpd.GeoDataFrame], *, on: str = "unit_id", method: str = "mean"
) -> gpd.GeoDataFrame:
    if not results:
        raise ValueError("No results provided")
    if method not in {"mean", "sum", "median", "min", "max"}:
        raise ValueError(f"Unsupported method: {method}")

    keys = list(results.keys())
    base = results[keys[0]][[on, "geometry"]].copy()
    crs = results[keys[0]].crs

    numeric_arrays = []
    for k in keys:
        df = results[k]
        if df.crs != crs:
            df = df.to_crs(crs)
        joined = base[[on]].merge(df.drop(columns=["geometry"]), on=on, how="left")
        vals = joined.select_dtypes(include=[np.number]).to_numpy()
        if vals.size == 0:
            continue
        # collapse columns per indicator by mean
        vals = np.nanmean(vals, axis=1)
        numeric_arrays.append(vals)

    if not numeric_arrays:
        raise ValueError("No numeric data found across results")

    stacked = np.vstack(numeric_arrays)
    if method == "mean":
        agg = np.nanmean(stacked, axis=0)
    elif method == "sum":
        agg = np.nansum(stacked, axis=0)
    elif method == "median":
        agg = np.nanmedian(stacked, axis=0)
    elif method == "min":
        agg = np.nanmin(stacked, axis=0)
    else:
        agg = np.nanmax(stacked, axis=0)

    out = base.copy()
    out["aggregated_value"] = agg
    return gpd.GeoDataFrame(out, crs=crs)


def summary(payload: gpd.GeoDataFrame) -> Dict[str, float]:
    numeric = payload.select_dtypes(include=[np.number])
    if numeric.empty:
        return {}
    stats = {}
    for col in numeric.columns:
        s = numeric[col]
        stats[col] = {
            "mean": float(s.mean()),
            "std": float(s.std()),
            "min": float(s.min()),
            "max": float(s.max()),
            "count": int(s.count()),
        }
    return stats
