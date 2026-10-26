"""Bundled package-data assets (shipped inside the ``ghsci`` wheel).

The Las Palmas example bundles its region, population, and GTFS inputs. A small
historical OSM extract remains a test/benchmark fixture, but that example's runs
select a complete provider PBF at runtime. The Las Palmas 2025 reference run
bundles every input, its map included, each pinned by SHA-256 (``BUNDLED_SHA256``,
``pinned_bundled_data_locator``). This module is the single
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

import re
from functools import lru_cache
from importlib import resources
from pathlib import Path

from ghsci._hashing import sha256_file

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

#: The Las Palmas 2025 reference run's own inputs: legacy GHSCI 4.16's worked
#: example (global-indicators 08f9614e, ``process/data/examples/ES_Las_Palmas_2025``),
#: copied byte for byte and renamed. The map is legacy's ``osmconvert`` clip of the
#: OpenStreetMap.fr extract of 2026-07-28 (``openstreetmap/las_palmas-260728.osm.pbf``),
#: the population legacy's clip of GHS-POP E2025 R2023A tile R6_C17
#: (``population/ghsl_100m/``), the timetable legacy's Guaguas feed
#: (``gtfs/gtfs_es_las_palmas_guaguas.zip``) and the urban centre legacy's one-record
#: GHS-UCDB R2024A excerpt (``urban_region/GHS_UCDB_R2024A_Las_Palmas.gpkg``). The
#: municipal boundary and the two photographs are the files above, which legacy ships
#: unchanged in this example too.
LAS_PALMAS_2025_OSM_PBF = "las_palmas_2025_osm_20260728.pbf"
LAS_PALMAS_2025_POP_TIF = "las_palmas_2025_ghs_pop_e2025_r2023a.tif"
LAS_PALMAS_2025_GTFS_ZIP = "las_palmas_2025_gtfs_guaguas.zip"
LAS_PALMAS_2025_URBAN_CENTRE_GPKG = "las_palmas_2025_urban_centre_r2024a.gpkg"
#: Derived, not copied: legacy builds its study region at run time and ships no copy,
#: so ``scripts/build_las_palmas_2025_region.py`` makes it from the boundary and the
#: urban centre above, as legacy's ``_01_create_study_region.py`` does.
LAS_PALMAS_2025_REGION_GEOJSON = "las_palmas_2025_urban_study_region.geojson"

#: The SHA-256 of each file the reference run reads. A
#: ``pinned_bundled_data_locator`` carries the digest into the example's config, and
#: resolving it refuses a file with other bytes.
BUNDLED_SHA256: dict[str, str] = {
    LAS_PALMAS_2025_OSM_PBF: (
        "aecd4829d7ce51df92c06795f84ca7563f131fe0716d96ae86994b54cf0923b2"
    ),
    LAS_PALMAS_2025_POP_TIF: (
        "228f6e3b48355a324e4422f2046c7d9308094684d7186d41f5906c36e0fe2764"
    ),
    LAS_PALMAS_2025_GTFS_ZIP: (
        "48915294d6adced371aebc6928d660ab60a31ae8525f4fabd51986dc4afcfb44"
    ),
    LAS_PALMAS_2025_URBAN_CENTRE_GPKG: (
        "966b209a2d57382c035504c786a1db7df4889814d10ff1a31719529772cefb63"
    ),
    LAS_PALMAS_2025_REGION_GEOJSON: (
        "121f2e24d08f19d76d65eff4a7810203a2e339266d4160cf6c3299f8757d3964"
    ),
    LAS_PALMAS_RAW_BOUNDARY_GEOJSON: (
        "837e21d5ae149c793add770c928f038a74388cb10a5a7fbbe05263debf60bd94"
    ),
    LAS_PALMAS_REPORT_COVER_JPG: (
        "070021ff526fa11087b6d5f56935fa51f5661770bfc7fe74eb49231dcc48ca22"
    ),
    LAS_PALMAS_REPORT_INTRODUCTION_JPG: (
        "1576091ef4498e53c21bacde7af44485143574ae1164486088b275622a52b87b"
    ),
}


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
        *BUNDLED_SHA256,
    }
)

#: Joins a locator to the digest it pins, as an image reference does
#: (``<name>@sha256:<digest>``): no filename here contains ``@``.
_PIN_SEPARATOR = "@sha256:"
_DIGEST = re.compile(r"[0-9a-f]{64}")


def bundled_data_locator(name: str) -> str:
    """The stable ``package://`` locator for a shipped example asset.

    Still stats the file (via ``bundled_data_path``) so a packaging regression
    keeps failing loudly at example construction, exactly as the absolute-path
    form did."""
    if name not in _LOCATOR_ASSET_NAMES:
        raise ValueError(f"{name!r} is not a locator-addressable bundled asset")
    bundled_data_path(name)
    return f"{PACKAGE_LOCATOR_PREFIX}{name}"


def pinned_bundled_data_locator(name: str) -> str:
    """``bundled_data_locator(name)`` with the file's SHA-256 from
    ``BUNDLED_SHA256`` appended, so the config that stores it names the exact
    bytes it was defined on. The digest is the constant, never the file's hash at
    the time of the call: a pin computed from the file would follow the file."""
    return f"{bundled_data_locator(name)}{_PIN_SEPARATOR}{BUNDLED_SHA256[name]}"


def is_package_locator(value: object) -> bool:
    return isinstance(value, str) and value.startswith(PACKAGE_LOCATOR_PREFIX)


@lru_cache(maxsize=32)
def _sha256_of(path: str, size: int, mtime_ns: int) -> str:
    """The file's SHA-256, once per (size, mtime): a pinned locator is resolved by
    the settings pages on every request, and the map is 4 MB."""
    return sha256_file(path)


def resolve_source_locator(value: object) -> object:
    """Resolve a ``package://ghsci.loaders.data/<name>`` locator to its absolute
    path (as ``str``); pass every other value through unchanged.

    Strict on anything that *claims* to be a locator: the remainder must be a
    bare filename in the exact allowlist (no separators, no traversal) and the
    file must exist. Erroring beats passthrough — a literal ``package://``
    string reaching fiona/rasterio would fail far away with a baffling message.
    A pinned locator (``<name>@sha256:<digest>``) also requires the file to have
    that digest: a pinned example never runs on other bytes.

    Raises ``ValueError`` on a malformed/unknown locator or a digest the file does
    not have; callers at config boundaries wrap it in their own error type."""
    if not is_package_locator(value):
        return value
    assert isinstance(value, str)
    name, separator, digest = value[len(PACKAGE_LOCATOR_PREFIX) :].partition(
        _PIN_SEPARATOR
    )
    if (
        name not in _LOCATOR_ASSET_NAMES
        or "/" in name
        or "\\" in name
        or (separator and not _DIGEST.fullmatch(digest))
    ):
        raise ValueError(
            f"unknown bundled-asset locator {value!r} — expected "
            f"{PACKAGE_LOCATOR_PREFIX}<name>[{_PIN_SEPARATOR}<64 hex digits>] with "
            f"<name> one of {sorted(_LOCATOR_ASSET_NAMES)}"
        )
    path = bundled_data_path(name)
    if separator:
        stat = path.stat()
        actual = _sha256_of(str(path), stat.st_size, stat.st_mtime_ns)
        if actual != digest:
            raise ValueError(
                f"bundled asset {name!r} does not have the sha256 its locator pins "
                f"({digest}); the installed file's is {actual}. The package data "
                "differs from the release that defined this example: reinstall it."
            )
    return str(path)


def example_asset_paths() -> frozenset[Path]:
    """EXACT resolved paths of the shipped example inputs — the uploads
    sandbox's extra allowlist. Only these files are trusted outside
    ``uploads_dir``; anything else in the data directory stays untrusted."""
    return frozenset(bundled_data_path(name).resolve() for name in _LOCATOR_ASSET_NAMES)
