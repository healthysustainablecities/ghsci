"""Bundled package-data assets (shipped inside the ``ghsci`` wheel).

The Las Palmas example bundles its region, population, and GTFS inputs. A small
historical OSM extract remains a test/benchmark fixture, but production example
runs select a complete provider PBF at runtime. This module is the single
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

#: The two layers ``LAS_PALMAS_REGION_GEOJSON`` was cut from — the runtime region is
#: the pre-derived ``urban_study_region`` = boundary ∩ urban centre (legacy
#: ``_01_create_study_region.py``). The boundary is blob-identical to legacy's copy;
#: the urban-centre GeoPackage is NOT: legacy 4.16 ships the GHS-UCDB R2024A file
#: (``urban_region/GHS_UCDB_R2024A_Las_Palmas.gpkg``), a different one.
#: The analysis never reads them. The example's report draws them on its
#: study-region map (``reporting.boundary_layers``), which is why they are in the
#: trusted example set below.
LAS_PALMAS_RAW_BOUNDARY_GEOJSON = "las_palmas_region_boundary.geojson"
LAS_PALMAS_URBAN_CENTRE_GPKG = "las_palmas_urban_centre.gpkg"

#: The example report's two photographs, blob-identical to legacy's example
#: images (``process/data/examples/ES_Las_Palmas_2025/images/``, MIT licence),
#: credited as legacy credits them (``settings/examples.py``).
LAS_PALMAS_REPORT_COVER_JPG = "las_palmas_report_cover.jpg"
LAS_PALMAS_REPORT_INTRODUCTION_JPG = "las_palmas_report_introduction.jpg"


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


#: Scheme prefix of a bundled-asset locator. A config that references a shipped
#: asset stores this logical form, NOT the absolute install path: the install
#: path embeds the release directory and changes on every deploy, which made the
#: example's config hash/fingerprint churn per release (false "out of date").
#: Resolution to a real path happens once, at the apply/read boundary
#: (``resolve_source_locator``).
PACKAGE_LOCATOR_PREFIX = f"package://{_DATA_PACKAGE}/"

#: The only names a locator may resolve to — the same exact-file trust set as
#: ``example_asset_paths``. An allowlist, never a directory: a locator is
#: config-supplied text, so resolution must not become a path oracle for
#: arbitrary shipped files.
_LOCATOR_ASSET_NAMES = frozenset(
    {
        LAS_PALMAS_REGION_GEOJSON,
        LAS_PALMAS_POP_TIF,
        LAS_PALMAS_GTFS_ZIP,
        LAS_PALMAS_RAW_BOUNDARY_GEOJSON,
        LAS_PALMAS_URBAN_CENTRE_GPKG,
        LAS_PALMAS_REPORT_COVER_JPG,
        LAS_PALMAS_REPORT_INTRODUCTION_JPG,
    }
)


def bundled_data_locator(name: str) -> str:
    """The stable ``package://`` locator for a shipped example asset.

    Still stats the file (via ``bundled_data_path``) so a packaging regression
    keeps failing loudly at example construction, exactly as the absolute-path
    form did."""
    if name not in _LOCATOR_ASSET_NAMES:
        raise ValueError(f"{name!r} is not a locator-addressable bundled asset")
    bundled_data_path(name)
    return f"{PACKAGE_LOCATOR_PREFIX}{name}"


def is_package_locator(value: object) -> bool:
    return isinstance(value, str) and value.startswith(PACKAGE_LOCATOR_PREFIX)


def resolve_source_locator(value: object) -> object:
    """Resolve a ``package://ghsci.loaders.data/<name>`` locator to its absolute
    path (as ``str``); pass every other value through unchanged.

    Strict on anything that *claims* to be a locator: the remainder must be a
    bare filename in the exact allowlist (no separators, no traversal) and the
    file must exist. Erroring beats passthrough — a literal ``package://``
    string reaching fiona/rasterio would fail far away with a baffling message.

    Raises ``ValueError`` on a malformed/unknown locator; callers at config
    boundaries wrap it in their own error type."""
    if not is_package_locator(value):
        return value
    assert isinstance(value, str)
    name = value[len(PACKAGE_LOCATOR_PREFIX) :]
    if name not in _LOCATOR_ASSET_NAMES or "/" in name or "\\" in name:
        raise ValueError(
            f"unknown bundled-asset locator {value!r} — expected "
            f"{PACKAGE_LOCATOR_PREFIX}<name> with <name> one of "
            f"{sorted(_LOCATOR_ASSET_NAMES)}"
        )
    return str(bundled_data_path(name))


def example_asset_paths() -> frozenset[Path]:
    """EXACT resolved paths of the shipped example inputs — the uploads
    sandbox's extra allowlist. Only these files are trusted outside
    ``uploads_dir``; anything else in the data directory stays untrusted."""
    return frozenset(
        bundled_data_path(name).resolve()
        for name in (
            LAS_PALMAS_REGION_GEOJSON,
            LAS_PALMAS_POP_TIF,
            LAS_PALMAS_GTFS_ZIP,
            LAS_PALMAS_RAW_BOUNDARY_GEOJSON,
            LAS_PALMAS_URBAN_CENTRE_GPKG,
            LAS_PALMAS_REPORT_COVER_JPG,
            LAS_PALMAS_REPORT_INTRODUCTION_JPG,
        )
    )
