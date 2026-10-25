"""Rebuild ``src/ghsci/loaders/data/las_palmas_2025_urban_study_region.geojson``.

The study region of legacy GHSCI 4.16's own Las Palmas reference run
(``process/data/examples/ES_Las_Palmas_2025`` at global-indicators 08f9614e): the
municipal boundary intersected with the GHS-UCDB R2024A urban centre
(``urban_intersection: true``). Legacy builds this polygon at run time and ships no
copy of it, so it is derived here from the same two files, both bundled
byte-identical to legacy's, the way legacy's ``_01_create_study_region.py`` does:

- both layers in the study's CRS, EPSG:5635 (legacy's ``ogr2ogr`` import);
- the urban centre selected with legacy's own filter;
- ``ST_Union(ST_Intersection(boundary, centre))``, polygons only
  (``ST_CollectionExtract(…, 3)``), as one MultiPolygon (``ST_Multi``).

Written in EPSG:4326, like the other bundled region. Run (no network):

    .venv/bin/python scripts/build_las_palmas_2025_region.py

Legacy's polygon comes out of PostGIS and PROJ 7.2.1; this one out of shapely and
pyproj, so a vertex the intersection makes can differ in its last digits. The area is
37.2106 km², inside the band legacy's own figures allow (379,235 people at 10,192 per
km² put it between 37.2072 and 37.2109 km²).
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pyogrio
import shapely

from ghsci.bundled_data import (
    LAS_PALMAS_2025_REGION_GEOJSON,
    LAS_PALMAS_2025_URBAN_CENTRE_GPKG,
    LAS_PALMAS_RAW_BOUNDARY_GEOJSON,
    bundled_data_path,
)

#: ``ES_Las_Palmas_2025.yml`` ``crs.srid``.
STUDY_CRS = "EPSG:5635"
#: ``ES_Las_Palmas_2025.yml`` ``urban_region.data``: layer and ``-where``.
URBAN_LAYER = "GHS_UCDB_THEME_GENERAL_CHARACTERISTICS_GLOBE_R2024A"
URBAN_WHERE = "GC_UCN_MAI_2025='Las Palmas de Gran Canaria' AND GC_CNT_GAD_2025='Spain'"
OUT = (
    Path(__file__).resolve().parents[1]
    / "src/ghsci/loaders/data"
    / LAS_PALMAS_2025_REGION_GEOJSON
)


def main() -> None:
    boundary = pyogrio.read_dataframe(
        bundled_data_path(LAS_PALMAS_RAW_BOUNDARY_GEOJSON)
    ).to_crs(STUDY_CRS)
    centre = pyogrio.read_dataframe(
        bundled_data_path(LAS_PALMAS_2025_URBAN_CENTRE_GPKG),
        layer=URBAN_LAYER,
        where=URBAN_WHERE,
    ).to_crs(STUDY_CRS)
    pieces = [
        shapely.intersection(a, b)
        for a in boundary.geometry
        for b in centre.geometry
        if a.intersects(b)
    ]
    union = shapely.union_all(pieces)
    polygons = [
        part
        for part in shapely.get_parts(union)
        if part.geom_type in {"Polygon", "MultiPolygon"}
    ]
    region = shapely.MultiPolygon(
        [p for part in polygons for p in shapely.get_parts(part)]
    )
    print(f"{region.area / 1e6:.4f} km2 in {STUDY_CRS}")
    frame = gpd.GeoDataFrame(geometry=[region], crs=STUDY_CRS).to_crs("EPSG:4326")
    OUT.unlink(missing_ok=True)
    pyogrio.write_dataframe(
        frame, OUT, driver="GeoJSON", layer="las_palmas_2025_urban_study_region_4326"
    )
    print(f"-> {OUT} ({OUT.stat().st_size} B)")


if __name__ == "__main__":
    main()
