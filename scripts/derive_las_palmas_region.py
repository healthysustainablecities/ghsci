#!/usr/bin/env python
"""Reproduce the bundled Las Palmas ``urban_study_region`` from its raw sources.

The runtime region asset (``las_palmas_urban_study_region.geojson``) is a *derived*
polygon: the legacy pipeline computes it once as
``ST_Union(ST_Intersection(study_region_boundary, urban_region))`` in the analysis CRS
(EPSG:5635) and v2 consumes that pre-derived ROI directly (no runtime clip). This script
makes the derivation reproducible-from-source: it re-runs the exact intersection from the
two bundled raw inputs (both blob-identical to
``healthysustainablecities/global-indicators@main``) and verifies the result matches the
shipped geojson.

    python scripts/derive_las_palmas_region.py            # verify (default): assert parity
    python scripts/derive_las_palmas_region.py --write    # regenerate the bundled geojson

Legacy source: ``process/subprocesses/_01_create_study_region.py`` (``urban_intersection: true``).
"""

from __future__ import annotations

import argparse
import sys

import geopandas as gpd
from shapely.geometry import MultiPolygon
from shapely.ops import unary_union

from ghsci.bundled_data import (
    LAS_PALMAS_RAW_BOUNDARY_GEOJSON,
    LAS_PALMAS_REGION_GEOJSON,
    LAS_PALMAS_URBAN_CENTRE_GPKG,
    bundled_data_path,
)

ANALYSIS_CRS = 5635  # REGCAN95 / LAEA Europe — the legacy Las Palmas analysis CRS
EXPECTED_AREA_SQKM = 62.988  # legacy indicators_region.csv = 62.98789962184057
AREA_TOL = 0.005  # ±0.5%
IOU_MIN = 0.9999


def derive_region() -> gpd.GeoSeries:
    """boundary ∩ urban_centre, unioned, in EPSG:4326 — the urban_study_region."""
    boundary = gpd.read_file(bundled_data_path(LAS_PALMAS_RAW_BOUNDARY_GEOJSON)).to_crs(
        ANALYSIS_CRS
    )
    urban = gpd.read_file(bundled_data_path(LAS_PALMAS_URBAN_CENTRE_GPKG)).to_crs(
        ANALYSIS_CRS
    )
    inter = unary_union(boundary.geometry.values).intersection(
        unary_union(urban.geometry.values)
    )
    # legacy casts to MultiPolygon(..., 5635); we store canonical 4326 like every
    # other v2 region feature.
    geom = inter if inter.geom_type == "MultiPolygon" else MultiPolygon([inter])
    return gpd.GeoSeries([geom], crs=ANALYSIS_CRS)


def _iou(a, b) -> float:
    return a.intersection(b).area / a.union(b).area


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--write",
        action="store_true",
        help="overwrite the bundled urban_study_region.geojson with the derivation",
    )
    args = ap.parse_args()

    derived_5635 = derive_region()
    area = float(derived_5635.area.iloc[0]) / 1e6
    da = abs(area - EXPECTED_AREA_SQKM) / EXPECTED_AREA_SQKM
    print(f"derived area = {area:.3f} km² (expected {EXPECTED_AREA_SQKM}; Δ={da:.4%})")
    assert da <= AREA_TOL, f"area {area:.3f} km² off by {da:.2%} (> {AREA_TOL:.1%})"

    derived_4326 = derived_5635.to_crs(4326)
    bundled_path = bundled_data_path(LAS_PALMAS_REGION_GEOJSON)

    if args.write:
        derived_4326.to_file(bundled_path, driver="GeoJSON")
        print(f"wrote {bundled_path}")

    bundled = gpd.read_file(bundled_path).to_crs(ANALYSIS_CRS)
    iou = _iou(
        unary_union(derived_5635.geometry.values),
        unary_union(bundled.geometry.values),
    )
    print(f"IoU(derived, bundled) = {iou:.6f} (min {IOU_MIN})")
    assert iou >= IOU_MIN, f"derived region diverges from bundled: IoU {iou:.6f}"
    print("OK — bundled region reproduced from raw sources")
    return 0


if __name__ == "__main__":
    sys.exit(main())
