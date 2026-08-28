"""Read a published generation snapshot with DuckDB.

The whole reader, because a snapshot is deliberately a plain directory of
parquet files described by a manifest: there is no catalog to consult, no
service to reach, and no format negotiation. Opening one registers a view per
file on an in-memory DuckDB connection and hands it back.

Why views over ``read_parquet`` rather than loading the files: DuckDB pushes
projections and filters into the parquet scan, so a query touching two columns
of a 200k-row layer reads two columns. Loading first would throw that away and
spend memory to do it.

Nothing here reaches the store. That is the point — an analysis running against
a snapshot cannot slow down request serving no matter how expensive it is, and
it sees a fixed generation rather than a table shifting under it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghsci.spatial.snapshots import (
    MANIFEST_NAME,
    OBSERVATIONS_NAME,
    RESULTS_NAME,
    SNAPSHOT_SCHEMA_VERSION,
    snapshots_root,
)
from ghsci.storage.duckdb.spatial_session import spatial_session


class SnapshotNotFoundError(FileNotFoundError):
    """No complete snapshot to read.

    Distinct from "the snapshot is empty": the materializer publishes its
    manifest last and writes a file even for an empty result, so a missing
    manifest means the build did not finish. Failing loudly here is what makes
    that guarantee worth having — a reader that silently returned no rows
    would turn an incomplete build into a wrong answer.
    """


@dataclass(frozen=True)
class GenerationSnapshot:
    """One generation's published snapshot, on disk."""

    directory: Path
    manifest: dict[str, Any]

    @property
    def data_generation(self) -> str:
        return str(self.manifest["data_generation"])

    @property
    def layers(self) -> tuple[str, ...]:
        """Layer slugs this snapshot carries, excluding the long tables."""
        return tuple(
            sorted(
                name.removesuffix(".parquet")
                for name in self.manifest.get("files", {})
                if name.endswith(".parquet")
                and name not in (OBSERVATIONS_NAME, RESULTS_NAME)
            )
        )

    @property
    def network(self) -> dict[str, Any] | None:
        """The network artifact's pointers, or None if the project has none.

        A snapshot references the network rather than copying it, so an
        analysis wanting edges opens these paths itself — they are the same
        immutable, content-addressed files the loader wrote.
        """
        reference = self.manifest.get("network")
        return dict(reference) if reference else None

    @contextmanager
    def session(self) -> Iterator[Any]:
        """A DuckDB connection with one view per file in this snapshot.

        Views are named for the file: ``grid_cell``, ``observations``,
        ``indicator_results``. Geometry columns arrive typed as ``GEOMETRY``
        (the files carry GeoParquet metadata), so spatial functions work
        without a conversion step.
        """
        with spatial_session() as con:
            for name in self.manifest.get("files", {}):
                path = self.directory / name
                if not path.is_file():
                    # The manifest lists what the build published. A file
                    # missing under it means someone deleted part of a
                    # snapshot; say so rather than registering a view that
                    # fails later with a parquet error.
                    raise SnapshotNotFoundError(
                        f"snapshot {self.data_generation} is missing {name}"
                    )
                # DuckDB cannot bind a parameter inside CREATE VIEW, so the
                # path is inlined. It comes from the manifest we wrote and the
                # directory we were handed, never from a request — but a single
                # quote in a directory name would still produce a broken view,
                # so it is escaped rather than trusted.
                literal = str(path).replace("'", "''")
                view = name.removesuffix(".parquet").replace('"', '""')
                con.execute(
                    f'CREATE VIEW "{view}" AS '  # noqa: S608 - escaped above
                    f"SELECT * FROM read_parquet('{literal}')"
                )
            yield con

    def wide(self, con: Any, type_slug: str) -> Any:
        """One row per feature of ``type_slug``, one column per indicator.

        The long results table pivoted back for the shape most analyses want.
        Done here rather than stored wide because the pivot depends on which
        indicators the caller cares about, and the stored file must not change
        shape between generations.
        """
        slugs = [
            str(row[0])
            for row in con.execute(
                "SELECT DISTINCT indicator_slug FROM indicator_results "
                "ORDER BY indicator_slug"
            ).fetchall()
        ]
        pivot = "".join(
            f", max(CASE WHEN r.indicator_slug = '{slug}' "
            f'THEN r.value_numeric END) AS "{slug}"'
            for slug in slugs
        )
        return con.execute(
            f'SELECT f.*{pivot} FROM "{type_slug}" f '  # noqa: S608 - see below
            "LEFT JOIN indicator_results r ON r.feature_id = f.id "
            "GROUP BY f.* ORDER BY f.id"
        )


def open_generation_snapshot(
    artifact_root: Path, data_generation: str | None = None
) -> GenerationSnapshot:
    """Open a project's snapshot: a named generation, or the most recent.

    "Most recent" is resolved from each manifest's ``created_at``, never from
    the directory name — generation ids are UUIDs, and uuid7's time ordering is
    a property of the id rather than a promise of the layout. Directories
    without a readable manifest are incomplete builds and are ignored entirely.
    """
    root = snapshots_root(artifact_root)
    if data_generation is not None:
        return _load(root / data_generation)
    candidates: list[tuple[str, GenerationSnapshot]] = []
    if root.is_dir():
        for directory in root.iterdir():
            try:
                snapshot = _load(directory)
            except (SnapshotNotFoundError, NotADirectoryError):
                continue
            candidates.append((str(snapshot.manifest.get("created_at", "")), snapshot))
    if not candidates:
        raise SnapshotNotFoundError(f"no complete snapshot under {root}")
    return max(candidates, key=lambda pair: pair[0])[1]


def _load(directory: Path) -> GenerationSnapshot:
    manifest_path = directory / MANIFEST_NAME
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as error:
        raise SnapshotNotFoundError(
            f"no complete snapshot at {directory} ({MANIFEST_NAME} is missing "
            "or unreadable — the build did not finish)"
        ) from error
    version = int(manifest.get("snapshot_schema_version", 0))
    if version > SNAPSHOT_SCHEMA_VERSION:
        raise SnapshotNotFoundError(
            f"snapshot at {directory} is schema version {version}; this build "
            f"reads up to {SNAPSHOT_SCHEMA_VERSION}"
        )
    return GenerationSnapshot(directory=directory, manifest=manifest)


__all__ = [
    "GenerationSnapshot",
    "SnapshotNotFoundError",
    "open_generation_snapshot",
]
