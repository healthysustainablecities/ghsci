"""Seed each fetched timetable's pin from the ``sha256`` its settings carried.

Run when the control plane opens (``SqliteControlPlane``), next to the OSM
back-fill. Kept out of ``cache_catalog`` on purpose: every loader's code
identity reads the cache catalog, and only the timetables' pins need GTFS's
names for its sources (``feed_source``).
"""

from __future__ import annotations

import sqlite3

from ghsci.settings.gtfs_links import feed_source
from ghsci.storage.sqlite._serde import from_json_text, to_json_text
from ghsci.storage.sqlite.transaction import atomic, fetch_all


def backfill_gtfs_pins(con: sqlite3.Connection) -> int:
    """Pin each fetched timetable to the copy its settings named before the
    feed's ``sha256`` left them.

    Read from each project's latest settings snapshot (what its last run used):
    one pin per ``sources.gtfs[i].params.fetch`` that carries a ``sha256``,
    named as ``GtfsLoader`` names it (``feed_source``), so its next run finds it
    and reads that copy, or fails by name when it is gone. A pin already there
    (a run since, or an update check) is never overwritten, so this is
    idempotent. Returns how many were added.
    """
    rows = fetch_all(
        con,
        "SELECT s.project_id, s.config_json, s.created_at "
        "FROM project_config_snapshot s "
        "WHERE s.config_version = (SELECT MAX(config_version) "
        "FROM project_config_snapshot WHERE project_id = s.project_id) "
        "AND s.config_json LIKE '%\"sha256\"%'",
    )
    added = 0
    with atomic(con):
        for row in rows:
            sources = from_json_text(row["config_json"]).get("sources")
            entries = sources.get("gtfs") if isinstance(sources, dict) else None
            for entry in entries if isinstance(entries, list) else []:
                params = entry.get("params") if isinstance(entry, dict) else None
                fetch = params.get("fetch") if isinstance(params, dict) else None
                if not (
                    isinstance(fetch, dict)
                    and isinstance(fetch.get("sha256"), str)
                    and fetch.get("provider")
                    and fetch.get("feed_id")
                ):
                    continue
                source = feed_source(fetch)
                # The fields of ``ghsci.loaders.types.ResolvedSource`` (the
                # cache may not import the loaders); a read validates it.
                resolved = {
                    "source_key": source.selector,
                    "provider": fetch["provider"],
                    "source_uri": source.uri,
                    "identity_sha256": fetch["sha256"],
                    "content_sha256": fetch["sha256"],
                    "resolved_at": row["created_at"],
                    "metadata": {"replaced_in_place": fetch["provider"] == "url"},
                }
                added += con.execute(
                    "INSERT INTO cache_project_sources (project_id, loader_role, "
                    "source_part, provider, source_key, identity_sha256, "
                    "selected_at, content_sha256, resolved_json) "
                    "VALUES (?, 'gtfs', ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT DO NOTHING",
                    (
                        row["project_id"],
                        source.part,
                        fetch["provider"],
                        source.selector,
                        fetch["sha256"],
                        row["created_at"],
                        fetch["sha256"],
                        to_json_text(resolved),
                    ),
                ).rowcount
    return added


__all__ = ["backfill_gtfs_pins"]
