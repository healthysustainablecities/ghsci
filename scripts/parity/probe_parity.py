#!/usr/bin/env python
"""Legacy↔v2 Las Palmas parity probe (scratch; data_parity/ is gitignored).

Reads the fresh v2 DuckDBs (primary = raster_pixels, variant = metric_regular) written by
run_parity.py, plus the legacy reference outputs, and emits a per-layer comparison to
data_parity/rerun/parity_report.json (+ a readable text summary on stdout).

    .venv/bin/python data_parity/probe_parity.py
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

CRS = 5635
LEG_DIR = Path(
    "/Users/rschifan/Desktop/projects/ghsci-example/example_ES_Las_Palmas_2023"
)
LEG_GPKG = LEG_DIR / "example_ES_Las_Palmas_2023_1600m_buffer.gpkg"
LEG_REGION_CSV = LEG_DIR / "example_ES_Las_Palmas_2023_indicators_region.csv"
SUMMARY = Path("data_parity/rerun/run_summary.json")
OUT = Path("data_parity/rerun/parity_report.json")

# region slug -> legacy CSV column (only the 3 that don't name-match directly)
REGION_ALIASES = {
    "intersection_count": "Intersections",
    "intersections_per_sqkm": "Intersections per sqkm",
    "pop_per_sqkm": "Population per sqkm",
}
# v2 sp_distance slug -> legacy indicators_sample_points column
DIST_MAP = {
    "sp_distance_fresh_food_market_m": "sp_nearest_node_fresh_food_market",
    "sp_distance_convenience_m": "sp_nearest_node_convenience",
    "sp_distance_public_transport_osm_m": "sp_nearest_node_pt_osm_any",
    "sp_distance_public_open_space_any_m": "sp_nearest_node_public_open_space_any",
    "sp_distance_public_open_space_large_m": "sp_nearest_node_public_open_space_large",
    "sp_distance_pt_stop_m": "sp_nearest_node_pt_gtfs_any",
    "sp_distance_pt_stop_headway_le_30_m": "sp_nearest_node_pt_gtfs_freq_30",
    "sp_distance_pt_stop_headway_le_20_m": "sp_nearest_node_pt_gtfs_freq_20",
}
ACCESS_SLUGS = [
    "sp_access_fresh_food_market_score",
    "sp_access_convenience_score",
    "sp_access_pt_osm_any_score",
    "sp_access_public_open_space_any_score",
    "sp_access_public_open_space_large_score",
    "sp_access_pt_gtfs_any_score",
    "sp_access_pt_gtfs_freq_30_score",
    "sp_access_pt_gtfs_freq_20_score",
    "sp_access_pt_any_score",
]


def _con(db: str) -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(db, read_only=True)
    c.execute("INSTALL spatial; LOAD spatial;")
    return c


def _ratio(v2: float, leg: float) -> float | None:
    return None if leg in (0, None) else round(v2 / leg, 4)


def region_grain(con) -> dict:
    rows = con.execute("""
        select rs.indicator_slug, r.value_numeric
        from curated.indicator_result_set rs
        join curated.indicator_result r on r.result_set_id = rs.id
        join curated.feature f on f.id = r.feature_id
        join curated.feature_type ft on ft.id = f.feature_type_id
        where ft.type_slug='region'
    """).fetchall()
    v2 = {s: v for s, v in rows}
    legdf = pd.read_csv(LEG_REGION_CSV)
    leg = {c: legdf.iloc[0][c] for c in legdf.columns}
    out = {}
    for slug, val in sorted(v2.items()):
        col = REGION_ALIASES.get(slug, slug)
        legval = leg.get(col)
        legf = float(legval) if legval is not None and str(legval) != "nan" else None
        out[slug] = {
            "v2": round(float(val), 4),
            "legacy": round(legf, 4) if legf is not None else None,
            "ratio": _ratio(float(val), legf) if legf is not None else None,
        }
    return out


def counts(con) -> dict:
    def feat(slug):
        return con.execute(
            """select count(*) from curated.feature f
               join curated.feature_type ft on ft.id=f.feature_type_id
               where ft.type_slug=? and f.is_current""",
            [slug],
        ).fetchone()[0]

    sentinel = json.loads(
        con.execute("""select f.attributes_json from curated.feature f
            join curated.feature_type ft on ft.id=f.feature_type_id
            where ft.type_slug='network' and f.is_current""").fetchone()[0]
    )
    poi = dict(
        con.execute("""select json_extract_string(f.attributes_json,'$.category_id'),
               count(*) from curated.feature f
               join curated.feature_type ft on ft.id=f.feature_type_id
               where ft.type_slug='poi' and f.is_current group by 1""").fetchall()
    )
    os_total, os_large = con.execute("""select count(*),
        sum(case when cast(json_extract_string(f.attributes_json,'$.area_ha') as double)>=1.5
                 then 1 else 0 end)
        from curated.feature f join curated.feature_type ft on ft.id=f.feature_type_id
        where ft.type_slug='open_space' and f.is_current""").fetchone()

    def leg_count(layer):
        return len(gpd.read_file(LEG_GPKG, layer=layer, columns=[]))

    leg_poi = dict(
        gpd.read_file(LEG_GPKG, layer="dest_type")[["dest_name", "count"]].values
    ) if "count" in gpd.read_file(LEG_GPKG, layer="dest_type", rows=1).columns else {}
    legdt = gpd.read_file(LEG_GPKG, layer="destinations")
    leg_poi_ct = legdt["dest_name"].value_counts().to_dict()
    aos = gpd.read_file(LEG_GPKG, layer="aos_public")
    return {
        "network_nodes": {"v2": sentinel["n_nodes"], "legacy": leg_count("nodes")},
        "network_edges_directed": {"v2": sentinel["n_edges"], "legacy_undirected_rows": leg_count("edges")},
        "sample_point": {"v2": feat("sample_point"), "legacy": leg_count("indicators_sample_points")},
        "pt_stop": {"v2": feat("pt_stop"), "legacy": leg_count("pt_stops_headway")},
        "open_space_total": {"v2": os_total, "legacy": len(aos)},
        "open_space_large_ge_1p5ha": {"v2": int(os_large), "legacy": int((aos["aos_ha_public"] > 1.5).sum())},
        "poi_by_category": {
            k: {"v2": poi.get(k, 0), "legacy": int(leg_poi_ct.get(k, 0))}
            for k in sorted(set(poi) | set(leg_poi_ct))
        },
    }


def _v2_sample_points(con) -> pd.DataFrame:
    """v2 sample_point x,y (EPSG:5635) + each dist/access value, pivoted by feature."""
    pts = con.execute("""
        select f.id, ST_X(f.geometry) x, ST_Y(f.geometry) y
        from curated.feature f join curated.feature_type ft on ft.id=f.feature_type_id
        where ft.type_slug='sample_point' and f.is_current
    """).fetch_df()
    slugs = list(DIST_MAP) + ACCESS_SLUGS + ["sp_local_nh_avg_pop_density",
                                             "sp_local_nh_avg_intersection_density"]
    for slug in slugs:
        vals = con.execute("""
            select r.feature_id id, r.value_numeric as v
            from curated.indicator_result_set rs
            join curated.indicator_result r on r.result_set_id=rs.id
            where rs.indicator_slug=?
        """, [slug]).fetch_df()
        pts = pts.merge(vals.rename(columns={"v": slug}), on="id", how="left")
    return pts


def per_point(con) -> dict:
    v2 = _v2_sample_points(con)
    leg = gpd.read_file(LEG_GPKG, layer="indicators_sample_points").to_crs(CRS)
    leg["x"] = leg.geometry.x
    leg["y"] = leg.geometry.y
    tree = cKDTree(leg[["x", "y"]].values)
    d, idx = tree.query(v2[["x", "y"]].values, k=1)
    matched = d <= 5.0
    v2m = v2[matched].reset_index(drop=True)
    legm = leg.iloc[idx[matched]].reset_index(drop=True)
    out = {"n_v2": len(v2), "n_legacy": len(leg), "n_matched_le5m": int(matched.sum())}
    dist = {}
    for slug, legcol in DIST_MAP.items():
        a = pd.to_numeric(v2m[slug], errors="coerce")
        b = pd.to_numeric(legm[legcol], errors="coerce")
        ok = a.notna() & b.notna()
        a, b = a[ok], b[ok]
        if len(a) < 10:
            continue
        dist[slug] = {
            "n": int(len(a)),
            "v2_median": round(float(a.median()), 2),
            "legacy_median": round(float(b.median()), 2),
            "median_abs_delta": round(float((a - b).abs().median()), 3),
            "pearson": round(float(np.corrcoef(a, b)[0, 1]), 4),
        }
    acc = {}
    for slug in ACCESS_SLUGS:
        if slug not in v2m or slug not in legm:
            continue
        a = pd.to_numeric(v2m[slug], errors="coerce")
        b = pd.to_numeric(legm[slug], errors="coerce")
        ok = a.notna() & b.notna()
        a, b = a[ok], b[ok]
        if len(a) < 10:
            continue
        acc[slug] = {
            "n": int(len(a)),
            "exact_match_pct": round(float((a == b).mean() * 100), 3),
            "v2_rate": round(float(a.mean() * 100), 3),
            "legacy_rate": round(float(b.mean() * 100), 3),
        }
    return {"match": out, "distances": dist, "access_scores": acc}


def gtfs_headway(con) -> dict:
    hw = con.execute("""
        select cast(json_extract_string(f.attributes_json,'$.headway_min') as double) h
        from curated.feature f join curated.feature_type ft on ft.id=f.feature_type_id
        where ft.type_slug='pt_stop' and f.is_current
    """).fetch_df()["h"].dropna()
    leg = gpd.read_file(LEG_GPKG, layer="pt_stops_headway")["headway"].dropna()

    def desc(s):
        return {
            "n": int(len(s)),
            "median": round(float(s.median()), 2),
            "mean": round(float(s.mean()), 2),
            "pct_le_20": round(float((s <= 20).mean() * 100), 1),
            "pct_le_30": round(float((s <= 30).mean() * 100), 1),
        }

    return {"v2": desc(hw), "legacy": desc(leg),
            "note": "method diff by design: v2 single representative day + direction-split; "
                    "legacy window-average, no split (examples.py:128-132)"}


def grid(primary_con, variant_db: str | None) -> dict:
    leg = gpd.read_file(LEG_GPKG, layer="indicators_100m_2020").to_crs(CRS)
    leg["cx"] = leg.geometry.centroid.x
    leg["cy"] = leg.geometry.centroid.y
    leg_pps = pd.to_numeric(leg["pop_per_sqkm"], errors="coerce")

    def v2_grid_pps(con):
        df = con.execute("""
            select ST_X(ST_Centroid(f.geometry)) cx, ST_Y(ST_Centroid(f.geometry)) cy,
                   r.value_numeric pps
            from curated.indicator_result_set rs
            join curated.indicator_result r on r.result_set_id=rs.id
            join curated.feature f on f.id=r.feature_id
            join curated.feature_type ft on ft.id=f.feature_type_id
            where rs.indicator_slug='population_per_sqkm' and ft.type_slug='grid_cell'
        """).fetch_df()
        # reproject centroids 4326->5635 (grid_cell stored 4326)
        gdf = gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(df.cx, df.cy), crs=4326).to_crs(CRS)
        df["cx"], df["cy"] = gdf.geometry.x, gdf.geometry.y
        return df

    out = {}
    # raster_pixels: match each LEGACY cell to nearest v2 cell -> prove coincidence via
    # match distance, then compare per-cell value on the coincident pairs.
    rp = v2_grid_pps(primary_con)
    tree = cKDTree(rp[["cx", "cy"]].values)
    d, idx = tree.query(leg[["cx", "cy"]].values, k=1)
    a = pd.to_numeric(rp["pps"].iloc[idx], errors="coerce").reset_index(drop=True)  # v2 (matched)
    b = leg_pps.reset_index(drop=True)  # legacy
    tight = d <= 5.0
    ok = tight & a.notna().values & b.notna().values & (b.values > 0)
    ratio = (a[ok].values / b[ok].values)
    out["raster_pixels_cell_to_cell"] = {
        "v2_cells": len(rp), "legacy_cells": len(leg),
        "legacy_matched_to_v2_within_5m": int((d <= 5.0).sum()),
        "match_dist_median_m": round(float(np.median(d)), 3),
        "match_dist_p95_m": round(float(np.percentile(d, 95)), 3),
        "n_value_pairs": int(ok.sum()),
        "median_ratio_v2_over_legacy": round(float(np.median(ratio)), 4),
        "pearson": round(float(np.corrcoef(a[ok], b[ok])[0, 1]), 4),
        "note": "coincident GHSL pixels (match dist ~0); residual = legacy Mollweide->5635 "
                "resample loss (~+8%, v2 conserves the raster)",
    }
    # metric_regular: compare at REGION grain (clipped, comparable) — the mass-conserving
    # analysis grid should track raster_pixels, both ~+6-8% over legacy's resampled product.
    if variant_db:
        vc = _con(variant_db)
        reg = dict(vc.execute("""
            select rs.indicator_slug, r.value_numeric
            from curated.indicator_result_set rs
            join curated.indicator_result r on r.result_set_id=rs.id
            join curated.feature f on f.id=r.feature_id
            join curated.feature_type ft on ft.id=f.feature_type_id
            where ft.type_slug='region'
        """).fetchall())
        legdf = pd.read_csv(LEG_REGION_CSV).iloc[0]
        mr = v2_grid_pps(vc)
        out["metric_regular"] = {
            "grid_cells_buffered": len(mr),
            "region_pop_per_sqkm": {
                "v2": round(float(reg.get("pop_per_sqkm", float("nan"))), 1),
                "legacy": round(float(legdf["Population per sqkm"]), 1),
                "ratio": _ratio(reg.get("pop_per_sqkm"), float(legdf["Population per sqkm"])),
            },
            "region_pop_nh_pop_density": {
                "v2": round(float(reg.get("pop_nh_pop_density", float("nan"))), 1),
                "legacy": round(float(legdf["pop_nh_pop_density"]), 1),
                "ratio": _ratio(reg.get("pop_nh_pop_density"), float(legdf["pop_nh_pop_density"])),
            },
            "note": "mass-conserving 100m fishnet; region-grain (clipped) comparison — the "
                    "grid tessellation differs from legacy so per-cell isn't 1:1, but the "
                    "conserved region density tracks raster_pixels",
        }
        vc.close()
    return out


def main() -> int:
    summ = json.loads(SUMMARY.read_text())
    prim = next(r for r in summ if r["label"].startswith("primary"))
    var = next((r for r in summ if r["label"].startswith("variant")), None)
    con = _con(prim["project_db"])
    report = {
        "primary_db": prim["project_db"],
        "variant_db": var["project_db"] if var else None,
        "region_grain": region_grain(con),
        "counts": counts(con),
        "per_point": per_point(con),
        "gtfs_headway": gtfs_headway(con),
        "grid": grid(con, var["project_db"] if var else None),
    }
    con.close()
    OUT.write_text(json.dumps(report, indent=2, default=str))
    print(f"wrote {OUT}\n")
    # readable summary
    print("== REGION GRAIN (v2 / legacy) ==")
    for s, d in report["region_grain"].items():
        print(f"  {s:48s} v2={d['v2']:<12} leg={d['legacy']:<12} ratio={d['ratio']}")
    print("\n== COUNTS ==")
    c = report["counts"]
    for k in ("network_nodes", "sample_point", "pt_stop", "open_space_total",
              "open_space_large_ge_1p5ha"):
        print(f"  {k:28s} {c[k]}")
    print("  poi_by_category:")
    for k, v in c["poi_by_category"].items():
        print(f"    {k:22s} {v}")
    print("\n== PER-POINT (matched <=5m) ==", report["per_point"]["match"])
    for s, d in report["per_point"]["distances"].items():
        print(f"  {s:44s} med|Δ|={d['median_abs_delta']:<7} corr={d['pearson']} "
              f"(v2 {d['v2_median']} / leg {d['legacy_median']})")
    for s, d in report["per_point"]["access_scores"].items():
        print(f"  {s:44s} exact={d['exact_match_pct']}% v2={d['v2_rate']} leg={d['legacy_rate']}")
    print("\n== GTFS HEADWAY ==", report["gtfs_headway"]["v2"], "vs", report["gtfs_headway"]["legacy"])
    print("\n== GRID ==")
    for k, v in report["grid"].items():
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
