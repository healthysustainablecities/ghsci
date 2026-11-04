"""The custom-areas section: the user's own polygons, reported as a grain (ADR 0020).

School districts, suburbs, census tracts: one uploaded file of polygons, whose
indicators are computed per polygon. Unset by default, so a project without a file
schedules nothing of this grain.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CustomAreasConfig(BaseModel):
    """One uploaded file of polygons."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    path: str
    """Server-side path of the uploaded file. Named ``path`` so ownership transfers
    and the uploads cutover carry it (``ghsci.uploads.CONFIG_PATH_FIELDS``)."""
    original_filename: str | None = None
    """Provenance/UI only: the name of the file as uploaded (``path`` is opaque), so
    the settings page can show it. Never a loader input."""
    name_column: str | None = None
    """Column holding each area's name. Empty: areas are numbered in file order."""
