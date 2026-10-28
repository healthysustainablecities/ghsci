"""SQLite-backed region thumbnails over the control plane.

One row per data-preparation output (0012). Read for the home page's cards
through the project's CURRENT data-preparation output, so a card always shows
the study area its prepared data was built from.
"""

from __future__ import annotations

import sqlite3
from typing import NamedTuple

from ghsci.storage.sqlite.transaction import atomic, execute, fetch_all

_DATA_PREPARATION = "data_preparation"


class RegionThumbnail(NamedTuple):
    area_km2: float
    #: An SVG path in a 160 x 100 box.
    outline_path: str


class SqliteRegionThumbnailRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    def put(self, phase_output_id: str, thumbnail: RegionThumbnail) -> None:
        """Idempotent: an output's region never changes, so a second write for
        the same output (a publication retried, two API processes filling at
        start) keeps the first."""
        with atomic(self._con):
            execute(
                self._con,
                "INSERT OR IGNORE INTO region_thumbnail "
                "(phase_output_id, area_km2, outline_path) VALUES (?, ?, ?)",
                (phase_output_id, thumbnail.area_km2, thumbnail.outline_path),
            )

    def by_project(self, scenario_key: str) -> dict[str, RegionThumbnail]:
        """The thumbnail of each project's current data-preparation output, keyed
        by project id. A project without one has no entry."""
        rows = fetch_all(
            self._con,
            "SELECT s.project_id, t.area_km2, t.outline_path "
            "FROM project_phase_state s "
            "JOIN region_thumbnail t ON t.phase_output_id = s.current_output_id "
            "WHERE s.phase_key = ? AND s.scenario_key = ?",
            (_DATA_PREPARATION, scenario_key),
        )
        return {
            row["project_id"]: RegionThumbnail(row["area_km2"], row["outline_path"])
            for row in rows
        }

    def missing(self, scenario_key: str) -> list[tuple[str, str]]:
        """``(project id, output id)`` of every current data-preparation output
        that has no thumbnail yet: those prepared before thumbnails existed, or
        whose thumbnail could not be drawn when they were published."""
        rows = fetch_all(
            self._con,
            "SELECT s.project_id, s.current_output_id FROM project_phase_state s "
            "LEFT JOIN region_thumbnail t ON t.phase_output_id = s.current_output_id "
            "WHERE s.phase_key = ? AND s.scenario_key = ? "
            "AND t.phase_output_id IS NULL",
            (_DATA_PREPARATION, scenario_key),
        )
        return [(row["project_id"], row["current_output_id"]) for row in rows]


__all__ = ["RegionThumbnail", "SqliteRegionThumbnailRepository"]
