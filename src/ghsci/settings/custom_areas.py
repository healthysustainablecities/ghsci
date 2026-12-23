"""The custom-areas section: the user's own polygons, reported as a grain (ADR 0020).

School districts, suburbs, census tracts: one uploaded file of polygons, whose
indicators are computed per polygon. Unset by default, so a project without a file
schedules nothing of this grain.
"""

from __future__ import annotations

from pydantic import field_validator

from ghsci.settings._base import CRSCode, SettingsModel


class CustomAreasConfig(SettingsModel):
    """One uploaded file of polygons."""

    path: str
    """Server-side path of the uploaded file. Named ``path`` so ownership transfers
    and the uploads cutover carry it (``ghsci.uploads.CONFIG_PATH_FIELDS``)."""
    original_filename: str | None = None
    """Provenance/UI only: the name of the file as uploaded (``path`` is opaque), so
    the settings page can show it. Never a loader input."""
    name_column: str | None = None
    """Column holding each area's name. Empty: areas are numbered in file order."""
    report_by_areas: bool = False
    """Report the project's results area by area as well as for the whole city."""
    layer: str | None = None
    """Layer to read from a file with several. Empty: the file's only layer."""
    where: str | None = None
    """Filter on the file's rows, e.g. ``kind == 'district'``. Empty: every row."""
    source_crs: CRSCode | None = None
    """Coordinate system of a file that does not state its own. Empty: the project's
    default source CRS (EPSG:4326 when unset)."""

    @field_validator("name_column", "layer", "where", "source_crs", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        """A blank string is "empty", as the field docs say: the run, the preview and
        the canonical params all see ``None``."""
        return None if isinstance(value, str) and not value.strip() else value
