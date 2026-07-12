"""Bundled package-data assets (shipped inside the ``ghsci`` wheel).

The Las Palmas example is a frozen, reproducible 2023-02-21 snapshot: its
region polygon (the legacy ``urban_study_region``) and its OSM extract ship
as package data so "Open example" needs no upload. This module is the single
resolver for those paths AND the source of the exact-file staging allowlist
(``example_asset_paths``) the uploads sandbox consults — an allowlist of
specific shipped files, deliberately never a directory root (a root would
trust every shipped asset for any user-supplied path).

Lives at the package top level (not ``settings``/``uploads``) so both can
import it without a cycle.

Paths resolve via ``importlib.resources`` assuming a non-zip install
(wheel/editable — true for every supported ghsci deployment; a zipimport
deployment would need ``resources.as_file`` materialisation instead).
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

_DATA_PACKAGE = "ghsci.loaders.data"

#: The example's shipped assets (see ``settings/examples.py``).
LAS_PALMAS_REGION_GEOJSON = "las_palmas_urban_study_region.geojson"
LAS_PALMAS_OSM_PBF = "las_palmas_osm_20230221.pbf"
LAS_PALMAS_POP_TIF = "las_palmas_ghs_pop_e2020_r2022a.tif"
LAS_PALMAS_GTFS_ZIP = "las_palmas_gtfs_guaguas_20230222.zip"

#: Provenance sources for ``LAS_PALMAS_REGION_GEOJSON`` — the runtime region is the
#: pre-derived ``urban_study_region`` = boundary ∩ urban centre (legacy
#: ``_01_create_study_region.py``). These two raw inputs (blob-identical to
#: ``healthysustainablecities/global-indicators@main``) + ``scripts/derive_las_palmas_region.py``
#: make that derivation reproducible. NOT used at apply time and deliberately NOT in
#: ``example_asset_paths`` — they are documentation of provenance, not trusted apply inputs.
LAS_PALMAS_RAW_BOUNDARY_GEOJSON = "las_palmas_region_boundary.geojson"
LAS_PALMAS_URBAN_CENTRE_GPKG = "las_palmas_urban_centre.gpkg"


def bundled_data_path(name: str) -> Path:
    """Absolute filesystem path of a file shipped in ``ghsci.loaders.data``.

    Raises ``FileNotFoundError`` eagerly so a packaging regression (asset
    missing from the wheel) fails loudly at example construction, not deep
    inside an apply."""
    path = Path(str(resources.files(_DATA_PACKAGE).joinpath(name)))
    if not path.is_file():
        raise FileNotFoundError(
            f"bundled data file {name!r} not found at {path} — "
            "packaging regression? (pyproject [tool.setuptools.package-data] "
            "must include 'loaders/data/*')"
        )
    return path


def example_asset_paths() -> frozenset[Path]:
    """EXACT resolved paths of the shipped example files — the uploads
    sandbox's extra allowlist. Only these two files are trusted outside
    ``uploads_dir``; anything else in the data directory stays untrusted."""
    return frozenset(
        bundled_data_path(name).resolve()
        for name in (
            LAS_PALMAS_REGION_GEOJSON,
            LAS_PALMAS_OSM_PBF,
            LAS_PALMAS_POP_TIF,
            LAS_PALMAS_GTFS_ZIP,
        )
    )
